# ruff: noqa: F811
"""A teacher's run and regrade outside the subject's window are refused before any hold (L3)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import TYPE_CHECKING, cast

import pytest
import sqlalchemy as sa

from lemely.core import coverage_window as cw
from lemely.core.schemas import ExamMetadata
from lemely.db.catalogue_repo import CatalogueService
from lemely.web.deps import get_catalogue_service
from lemely.web.routers import student, teacher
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
#: 0580 marks from 2016 (T0.3a), so its too-old sentence names 2016.
TOO_OLD_SENTENCE = cw.too_old_message(cw.first_year("0580"))
TOO_OLD = ("May/June", 2015, TOO_OLD_SENTENCE)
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


def test_a_teacher_own_scheme_is_marked_on_a_pre_2016_paper(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Owner decision 147: the attached scheme lifts "too old" only.
    _seed_subject(pg_sessionmaker, "0580")
    _teacher_detects(monkeypatch, client, pg_sessionmaker, _meta("May/June", 2015))
    resolved: list[str] = []

    def _resolve(*_a: object, **_k: object) -> None:
        resolved.append("resolve_mark_scheme")

    monkeypatch.setattr(student, "resolve_mark_scheme", _resolve)
    row = _settle(paper_repo, _upload(client, scheme=True))
    assert resolved == ["resolve_mark_scheme"]  # the run got past the window check
    assert row.error != TOO_OLD_SENTENCE


def test_a_teacher_pre_2016_paper_with_the_built_in_scheme_is_still_refused(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0580")
    _teacher_detects(monkeypatch, client, pg_sessionmaker, _meta("May/June", 2015))
    _forbid_scheme_work(monkeypatch)
    row = _settle(paper_repo, _upload(client, scheme=False))
    assert row.error == TOO_OLD_SENTENCE


def test_a_teacher_own_scheme_does_not_lift_the_too_new_refusal(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0580")
    _teacher_detects(monkeypatch, client, pg_sessionmaker, _meta("Oct/Nov", 2026))
    _forbid_scheme_work(monkeypatch)
    row = _settle(paper_repo, _upload(client, scheme=True))
    assert row.error == cw.PAPER_TOO_NEW_MESSAGE


def _regrade_with_scheme(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    sm: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    month: str,
    year: int,
    *,
    own_scheme: bool,
) -> tuple[int, str]:
    _seed_subject(sm, "0580")
    started: list[str] = []
    monkeypatch.setattr(teacher, "_start_run_if_claimed", lambda *a, **k: started.append("run"))
    cast("FastAPI", client.app).dependency_overrides[get_catalogue_service] = lambda: (
        CatalogueService(sm)
    )
    paper_id = _seed_graded_paper(paper_repo, storage_backend, teacher_user, _report())
    paper_repo.set_metadata(uuid.UUID(paper_id), _meta(month, year))
    if own_scheme:
        with sm() as session, session.begin():
            session.execute(
                sa.text("UPDATE teacher_papers SET scheme_storage_path = 'teacher/x/ms.pdf'")
            )
    response = client.post(f"/api/papers/{paper_id}/regrade")
    return response.status_code, response.text


def test_a_teacher_regrade_with_their_own_scheme_may_mark_a_pre_2016_paper(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status, text = _regrade_with_scheme(
        client,
        paper_repo,
        storage_backend,
        teacher_user,
        pg_sessionmaker,
        monkeypatch,
        "May/June",
        2015,
        own_scheme=True,
    )
    assert status == 202
    assert TOO_OLD_SENTENCE not in text


def test_a_teacher_regrade_without_their_own_scheme_is_still_refused_when_too_old(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status, text = _regrade_with_scheme(
        client,
        paper_repo,
        storage_backend,
        teacher_user,
        pg_sessionmaker,
        monkeypatch,
        "May/June",
        2015,
        own_scheme=False,
    )
    assert status == 409
    assert TOO_OLD_SENTENCE in text


def test_a_teacher_regrade_own_scheme_does_not_lift_the_too_new_refusal(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    status, text = _regrade_with_scheme(
        client,
        paper_repo,
        storage_backend,
        teacher_user,
        pg_sessionmaker,
        monkeypatch,
        "Oct/Nov",
        2026,
        own_scheme=True,
    )
    assert status == 409
    assert cw.PAPER_TOO_NEW_MESSAGE in text
