"""A student cannot self-mark an integrity-flagged question of a released teacher paper, over HTTP.

The service tests (``test_released_self_review``) prove the rule; these prove the student routes
apply it: the question list does not offer the flagged question, and the self-review routes answer
the same 404 as for any question that is not open, with no wording that names the reason.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from lemely.db.attempt_repo import AttemptRepository
from lemely.db.models.enums import Role, SessionMonth, UploadStatus
from lemely.db.models.thresholds import ComponentThreshold
from lemely.db.self_review_repo import SelfReviewService
from lemely.db.teacher_paper_repo import _stored_report
from lemely.io.grade_boundaries import GradeBoundaryStore, invalidate_reference_cache
from lemely.web import create_app
from lemely.web.deps import AuthContext, get_auth_context, get_self_review_service
from scripts.e2e_fixtures import BOUNDARY_FIXTURE_ROWS
from tests.cover_link_fixtures import repo_for, seed_world
from tests.marking_fixtures import pg_sessionmaker, seed_teacher_paper  # noqa: F401
from tests.test_released_attempt import RUN_STARTED, _batch
from tests.test_released_copy_reasons import _purge
from tests.test_released_self_review import FLAGGED, OTHER, _flagged_question
from tests.test_self_review_repo import _low, _qr_id, _report, _scheme

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

_FULL_PASS = {
    "points": [{"markPointId": pid, "earned": True, "evidence": None} for pid in ("p1", "p2")]
}


@pytest.fixture
def client(pg_sessionmaker: sessionmaker[Session]) -> Iterator[TestClient]:  # noqa: F811
    sm = pg_sessionmaker
    with sm.begin() as session:
        session.add_all(
            ComponentThreshold(
                subject_code=subject,
                session_month=SessionMonth.may_june,
                session_year=year,
                paper_number=paper,
                paper_variant=1,
                max_mark=max_mark,
                thresholds=thresholds,
                verified=True,
                source_url=source_url,
            )
            for subject, year, paper, max_mark, thresholds, source_url in BOUNDARY_FIXTURE_ROWS
        )
    invalidate_reference_cache()
    app = create_app()
    app.dependency_overrides[get_self_review_service] = lambda: SelfReviewService(
        sm, judge=None, boundary_store=GradeBoundaryStore(sm)
    )
    yield TestClient(app)
    app.dependency_overrides.clear()
    invalidate_reference_cache()


def _as_student(client: TestClient, user: uuid.UUID) -> None:
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(user), role=Role.student.value
    )


def test_the_student_routes_do_not_open_a_flagged_released_question(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    client: TestClient,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = seed_teacher_paper(
        sm,
        w.t1,
        batch_id=_batch(sm, w.t1, released=True),
        student_id=w.amira,
        status=UploadStatus.complete,
        link_state="confirmed",
        report_json=_stored_report(_report([_flagged_question(), _low(OTHER)])),  # type: ignore[list-item]
        mark_scheme_json=_scheme().model_dump(mode="json"),
        run_started_at=RUN_STARTED,
    )
    attempt = repo_for(sm).sync_released_attempt(paper, AttemptRepository(sm))
    assert attempt is not None
    _as_student(client, w.amira)
    flagged_qr = _qr_id(sm, attempt, FLAGGED)
    open_qr = _qr_id(sm, attempt, OTHER)

    rows = {
        r["questionId"]: r for r in client.get(f"/api/student/attempts/{attempt}/questions").json()
    }
    assert rows[FLAGGED]["questionResultId"] is None
    assert rows[OTHER]["questionResultId"] == str(open_qr)

    base = f"/api/student/attempts/{attempt}/questions/{flagged_qr}/self-review"
    for res in (client.get(base), client.post(base, json=_FULL_PASS)):
        assert res.status_code == 404, res.text
        assert "plagiar" not in res.text.lower()
        assert "integrity" not in res.text.lower()

    still_open = client.get(f"/api/student/attempts/{attempt}/questions/{open_qr}/self-review")
    assert still_open.status_code == 200, still_open.text


def test_the_student_routes_refuse_a_flagged_question_after_a_purge(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    client: TestClient,
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    paper = seed_teacher_paper(
        sm,
        w.t1,
        batch_id=_batch(sm, w.t1, released=True),
        student_id=w.amira,
        status=UploadStatus.complete,
        link_state="confirmed",
        report_json=_stored_report(_report([_flagged_question(), _low(OTHER)])),  # type: ignore[list-item]
        mark_scheme_json=_scheme().model_dump(mode="json"),
        run_started_at=RUN_STARTED,
    )
    attempt = repo_for(sm).sync_released_attempt(paper, AttemptRepository(sm))
    assert attempt is not None
    _purge(sm, w.t1)
    _as_student(client, w.amira)
    flagged_qr = _qr_id(sm, attempt, FLAGGED)

    rows = {
        r["questionId"]: r for r in client.get(f"/api/student/attempts/{attempt}/questions").json()
    }
    assert rows[FLAGGED]["questionResultId"] is None
    base = f"/api/student/attempts/{attempt}/questions/{flagged_qr}/self-review"
    for res in (client.get(base), client.post(base, json=_FULL_PASS)):
        assert res.status_code == 404, res.text
        assert "plagiar" not in res.text.lower()
