# ruff: noqa: F811
"""Teacher upload/regrade refuse retired subjects and practical papers (launch-subjects A4)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, cast

import pytest
from sqlalchemy import select

from lemely.core.schemas import ExamMetadata
from lemely.db.catalogue_repo import (
    INACTIVE_UPLOAD_MESSAGE,
    PRACTICAL_PAPER_MESSAGE,
    CatalogueService,
)
from lemely.db.models.enums import UploadStatus
from lemely.db.models.usage import UsageJob, UsageJobStatus
from lemely.web.deps import get_catalogue_service
from lemely.web.routers import student, teacher
from lemely.web.services import grading
from lemely.web.usage import get_usage_meter
from tests.bulk_upload_fixtures import FakeExtractor
from tests.test_inactive_subject_upload import _meta, _seed_paper, _seed_subject
from tests.test_web_teacher import (  # noqa: F401
    _report,
    _scheme,
    _seed_graded_paper,
    _settle,
    _upload,
    client,
    corpus_repo,
    gemini_client,
    history_store,
    paper_repo,
    pg_sessionmaker,
    settings,
    storage_backend,
    teacher_user,
)
from tests.usage_helpers import enforcing_meter, give, jobs_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.teacher_paper_repo import TeacherPaperRepository
    from tests.storage_fakes import FakeStorageBackend


class _Extractor(FakeExtractor):
    """The cover reader a batch paper uses, and the exam-only call any other paper makes."""

    def __call__(self, _scan_path: object) -> ExamMetadata | None:
        return self.metadata


def _detect(
    monkeypatch: pytest.MonkeyPatch,
    client: TestClient,
    sm: sessionmaker[Session],
    code: str,
    paper: int,
) -> None:
    cast("FastAPI", client.app).dependency_overrides[get_catalogue_service] = lambda: (
        CatalogueService(sm)
    )
    meta = ExamMetadata(
        subject_code=code,
        paper_number=paper,
        paper_variant=1,
        session_month="May/June",
        session_year=2023,
    )
    extractor = _Extractor(metadata=meta)
    monkeypatch.setattr(teacher, "_detection_available", lambda _s: True)
    monkeypatch.setattr(teacher, "ScanMetadataExtractor", lambda _client: extractor)


def _forbid_scheme_work(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any scheme lookup, extraction or marking call means a refused paper cost something."""

    def spy(name: str) -> Callable[..., object]:
        def _fail(*_a: object, **_k: object) -> object:
            raise AssertionError(f"{name} ran for a refused paper")

        return _fail

    monkeypatch.setattr(student, "resolve_mark_scheme", spy("resolve_mark_scheme"))
    monkeypatch.setattr(grading, "extract_answers", spy("extract_answers"))
    monkeypatch.setattr(grading, "grade_paper", spy("grade_paper"))


def _nothing_held_or_charged(sm: sessionmaker[Session]) -> None:
    with sm() as session:
        jobs = session.scalars(select(UsageJob)).all()
    assert all(j.status is not UsageJobStatus.open for j in jobs)
    assert all(j.charged == 0 for j in jobs)


def test_teacher_upload_inactive_subject_refused(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    _detect(monkeypatch, client, pg_sessionmaker, "0606", 1)
    _forbid_scheme_work(monkeypatch)
    row = _settle(paper_repo, _upload(client, scheme=False))
    assert row.error == INACTIVE_UPLOAD_MESSAGE
    _nothing_held_or_charged(pg_sessionmaker)


def test_teacher_upload_practical_paper_refused(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0610")
    _seed_paper(pg_sessionmaker, "0610", 5, practical=True)
    _detect(monkeypatch, client, pg_sessionmaker, "0610", 5)
    _forbid_scheme_work(monkeypatch)
    row = _settle(paper_repo, _upload(client, scheme=False))
    assert row.error == PRACTICAL_PAPER_MESSAGE
    _nothing_held_or_charged(pg_sessionmaker)


def test_teacher_regrade_inactive_subject_refused(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    _detect(monkeypatch, client, pg_sessionmaker, "0606", 1)
    paper_id = _upload(client, scheme=False)
    _settle(paper_repo, paper_id)
    resp = client.post(f"/api/papers/{paper_id}/regrade")
    assert resp.status_code == 409
    assert "no longer offered" in resp.text
    _nothing_held_or_charged(pg_sessionmaker)
    assert uuid.UUID(paper_id)


@pytest.mark.parametrize("refusal_source", ["scheme", "report"])
def test_regrade_checks_all_stored_identities_before_hold(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    refusal_source: str,
) -> None:
    give(pg_sessionmaker, teacher_user, units=10_000)
    cast("FastAPI", client.app).dependency_overrides[get_usage_meter] = lambda: enforcing_meter(
        pg_sessionmaker
    )
    _seed_subject(pg_sessionmaker, "0610")
    _seed_paper(pg_sessionmaker, "0610", 5, practical=True)
    _seed_subject(pg_sessionmaker, "0606", active=False)
    _detect(monkeypatch, client, pg_sessionmaker, "0610", 6)
    report = _report()
    if refusal_source == "report":
        report.correction.metadata = _meta("0606", 1)
    paper_id = _seed_graded_paper(paper_repo, storage_backend, teacher_user, report)
    pid = uuid.UUID(paper_id)
    paper_repo.set_metadata(pid, _meta("0610", 6))
    scheme = _scheme()
    scheme.metadata = scheme.metadata.model_copy(
        update={"subject_code": "0610", "paper_number": 5 if refusal_source == "scheme" else 6}
    )
    paper_repo.set_mark_scheme(pid, scheme)

    response = client.post(f"/api/papers/{paper_id}/regrade")
    row = _settle(paper_repo, paper_id)
    assert response.status_code == 409
    assert row.status is UploadStatus.complete
    assert jobs_for(pg_sessionmaker, teacher_user) == []
    detail = client.get(f"/api/papers/{paper_id}").json()
    assert detail["awardedMarks"] == report.correction.awarded_marks


def test_late_regrade_refusal_releases_hold_and_preserves_grade(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    give(pg_sessionmaker, teacher_user, units=10_000)
    cast("FastAPI", client.app).dependency_overrides[get_usage_meter] = lambda: enforcing_meter(
        pg_sessionmaker
    )
    _seed_subject(pg_sessionmaker, "0606", active=False)
    _detect(monkeypatch, client, pg_sessionmaker, "0606", 1)
    report = _report()
    paper_id = _seed_graded_paper(paper_repo, storage_backend, teacher_user, report)

    assert client.post(f"/api/papers/{paper_id}/regrade").status_code == 202
    row = _settle(paper_repo, paper_id)
    [job] = jobs_for(pg_sessionmaker, teacher_user)
    assert (job.status, job.charged) == (UsageJobStatus.released, 0)
    assert row.error is not None and "no longer offered" in row.error
    detail = client.get(f"/api/papers/{paper_id}").json()
    assert detail["kind"] == "review"
    assert detail["awardedMarks"] == report.correction.awarded_marks
    assert detail["questions"]


@pytest.mark.parametrize("route", ["preview", "generate"])
@pytest.mark.parametrize("inferred", [False, True])
def test_quiz_for_retired_subject_refused_before_hold(
    client: TestClient,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    inferred: bool,
) -> None:
    give(pg_sessionmaker, teacher_user, units=10_000)
    app = cast("FastAPI", client.app)
    app.dependency_overrides[get_usage_meter] = lambda: enforcing_meter(pg_sessionmaker)
    app.dependency_overrides[get_catalogue_service] = lambda: CatalogueService(pg_sessionmaker)
    _seed_subject(pg_sessionmaker, "0606", active=False)

    def _never(*_a: object, **_k: object) -> None:
        raise AssertionError("the builder ran for a retired subject")

    monkeypatch.setattr(teacher, "_build_quiz", _never)
    monkeypatch.setattr(teacher, "_infer_subject_code", lambda _h: "0606")
    params = {} if inferred else {"subject_code": "0606"}

    response = client.post(f"/api/quizzes/{route}", params=params)
    assert response.status_code == 422, response.text
    assert "no longer offered" in response.text
    assert jobs_for(pg_sessionmaker, teacher_user) == []
