# ruff: noqa: F811
"""A teacher's run and regrade outside the subject's window are refused before any hold (L3)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import TYPE_CHECKING, cast

import pytest

from lemely.core import coverage_window as cw
from lemely.core.schemas import ExamMetadata
from lemely.db.catalogue_repo import CatalogueService
from lemely.web.deps import get_catalogue_service
from lemely.web.routers import teacher
from lemely.web.usage import get_usage_meter
from tests.sandbox_fixtures import in_process_sandbox  # noqa: F401
from tests.test_inactive_subject_teacher import (
    _Extractor,
    _forbid_scheme_work,
    _nothing_held_or_charged,
)
from tests.test_inactive_subject_upload import _seed_subject
from tests.test_web_teacher import (  # noqa: F401
    _report,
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
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.teacher_paper_repo import TeacherPaperRepository
    from tests.storage_fakes import FakeStorageBackend

TODAY = date(2026, 12, 8)
TOO_OLD = ("May/June", 2018, cw.PAPER_TOO_OLD_MESSAGE)
TOO_NEW = ("Oct/Nov", 2026, cw.PAPER_TOO_NEW_MESSAGE)
# Owner decision 128: 0580 May/June 2026 paper 41 (what ``_meta`` names) has no scheme anywhere.
NO_SCHEME = ("May/June", 2026, cw.PAPER_TOO_NEW_MESSAGE)


@pytest.fixture(autouse=True)
def _fixed_today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cw, "today_utc", lambda: TODAY)


def _meta(month: str, year: int) -> ExamMetadata:
    return ExamMetadata(
        subject_code="0580",
        paper_number=4,
        paper_variant=1,
        session_month=month,  # type: ignore[arg-type]
        session_year=year,
    )


# -- the teacher's run and regrade ------------------------------------------------------------


def _teacher_detects(
    monkeypatch: pytest.MonkeyPatch,
    api: TestClient,
    sm: sessionmaker[Session],
    metadata: ExamMetadata,
) -> None:
    cast("FastAPI", api.app).dependency_overrides[get_catalogue_service] = lambda: CatalogueService(
        sm
    )
    monkeypatch.setattr(teacher, "_detection_available", lambda _s: True)
    extractor = _Extractor(metadata=metadata)
    monkeypatch.setattr(teacher, "ScanMetadataExtractor", lambda _client: extractor)


@pytest.mark.parametrize(("month", "year", "sentence"), [TOO_OLD, TOO_NEW, NO_SCHEME])
def test_a_teacher_upload_outside_the_window_is_refused_before_any_hold(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    month: str,
    year: int,
    sentence: str,
) -> None:
    give(pg_sessionmaker, teacher_user, units=10_000)
    cast("FastAPI", client.app).dependency_overrides[get_usage_meter] = lambda: enforcing_meter(
        pg_sessionmaker
    )
    _seed_subject(pg_sessionmaker, "0580")
    _teacher_detects(monkeypatch, client, pg_sessionmaker, _meta(month, year))
    _forbid_scheme_work(monkeypatch)
    row = _settle(paper_repo, _upload(client, scheme=False))
    assert row.error == sentence
    _nothing_held_or_charged(pg_sessionmaker)
    assert [j for j in jobs_for(pg_sessionmaker, teacher_user) if j.charged] == []


@pytest.mark.parametrize(("month", "year", "sentence"), [TOO_OLD, TOO_NEW, NO_SCHEME])
def test_a_teacher_regrade_outside_the_window_is_refused_before_any_hold(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    month: str,
    year: int,
    sentence: str,
) -> None:
    give(pg_sessionmaker, teacher_user, units=10_000)
    cast("FastAPI", client.app).dependency_overrides[get_usage_meter] = lambda: enforcing_meter(
        pg_sessionmaker
    )
    _seed_subject(pg_sessionmaker, "0580")
    _teacher_detects(monkeypatch, client, pg_sessionmaker, _meta("May/June", 2023))
    report = _report()
    paper_id = _seed_graded_paper(paper_repo, storage_backend, teacher_user, report)
    paper_repo.set_metadata(uuid.UUID(paper_id), _meta(month, year))

    response = client.post(f"/api/papers/{paper_id}/regrade")

    assert response.status_code == 409
    assert sentence in response.text
    assert jobs_for(pg_sessionmaker, teacher_user) == []
    detail = client.get(f"/api/papers/{paper_id}").json()
    assert detail["awardedMarks"] == report.correction.awarded_marks  # the earlier grade stays
