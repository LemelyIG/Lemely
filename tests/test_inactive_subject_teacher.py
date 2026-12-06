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
from lemely.db.models.usage import UsageJob, UsageJobStatus
from lemely.web.deps import get_catalogue_service
from lemely.web.routers import student, teacher
from lemely.web.services import grading
from tests.bulk_upload_fixtures import FakeExtractor
from tests.test_inactive_subject_upload import _seed_paper, _seed_subject
from tests.test_web_teacher import (  # noqa: F401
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

if TYPE_CHECKING:
    from collections.abc import Callable

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.teacher_paper_repo import TeacherPaperRepository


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
    extractor = FakeExtractor(metadata=meta)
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
