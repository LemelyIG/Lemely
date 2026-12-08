# ruff: noqa: F811
"""Inactive subjects are read-only and practical papers are refused (launch-subjects A4)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, cast

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from lemely.core.schemas import ExamMetadata
from lemely.db.catalogue_repo import (
    INACTIVE_UPLOAD_MESSAGE,
    PRACTICAL_PAPER_MESSAGE,
    CatalogueService,
)
from lemely.db.models import Subject
from lemely.db.models.attempts import Upload
from lemely.db.models.catalogue import SyllabusPaper
from lemely.db.models.enums import UploadStatus
from lemely.db.models.marking import MarkingProgress
from lemely.db.models.profiles import StudentSubjectEnrolment
from lemely.db.models.usage import UsageJob, UsageJobStatus
from lemely.db.practice_repo import PracticeRequest, PracticeService, PracticeUnavailableError
from lemely.db.student_profile_repo import StudentProfileService, StudentProfileValidationError
from lemely.web.deps import get_catalogue_service
from lemely.web.routers import student
from lemely.web.usage import get_usage_meter
from tests.test_student_correct import (  # noqa: F401
    client,
    corpus_repo,
    gemini_client,
    pg_sessionmaker,
    settings,
)
from tests.usage_helpers import enforcing_meter, give, jobs_for

if TYPE_CHECKING:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from lemely.db.upload_repo import StudentUploadRepository


def _seed_subject(sm: sessionmaker[Session], code: str, *, active: bool = True) -> None:
    with sm.begin() as session:
        session.add(Subject(code=code, name=code, active=active))


def _seed_paper(sm: sessionmaker[Session], code: str, number: int, *, practical: bool) -> None:
    with sm.begin() as session:
        session.add(
            SyllabusPaper(
                subject_code=code,
                paper_number=number,
                name=f"Paper {number}",
                duration_minutes=60,
                total_marks=40,
                practical=practical,
                source_document="x",
                source_url="x",
                syllabus_version="x",
            )
        )


def _user(sm: sessionmaker[Session]) -> uuid.UUID:
    from lemely.db.models import User
    from lemely.db.models.enums import Role

    uid = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=Role.student))
    return uid


def test_add_inactive_subject_refused(pg_sessionmaker: sessionmaker[Session]) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    user = _user(pg_sessionmaker)
    with pytest.raises(StudentProfileValidationError):
        StudentProfileService(pg_sessionmaker).upsert_enrolment(user, "0606")


def test_existing_inactive_enrolment_resave_ok(pg_sessionmaker: sessionmaker[Session]) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    user = _user(pg_sessionmaker)
    with pg_sessionmaker.begin() as session:
        session.add(StudentSubjectEnrolment(user_id=user, subject_code="0606"))
    row = StudentProfileService(pg_sessionmaker).upsert_enrolment(user, "0606", target_grade="A")
    assert row.subject_code == "0606"


def test_practice_inactive_subject_refused(pg_sessionmaker: sessionmaker[Session]) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    user = _user(pg_sessionmaker)
    with pytest.raises(PracticeUnavailableError):
        PracticeService(pg_sessionmaker).create(user, PracticeRequest(subject_code="0606", count=5))


def _correct(
    client_t: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
    metadata: ExamMetadata | None,
    sm: sessionmaker[Session],
) -> tuple[str, str, StudentUploadRepository]:
    api, user_id, repo = client_t
    cast("FastAPI", api.app).dependency_overrides[get_catalogue_service] = lambda: CatalogueService(
        sm
    )
    monkeypatch.setattr(student, "llm_key_configured", lambda *a, **k: True)

    class _Detector:
        def __init__(self, _c: object) -> None: ...

        def __call__(self, _p: object) -> ExamMetadata | None:
            return metadata

    monkeypatch.setattr(student, "ScanMetadataExtractor", _Detector)
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]
    resp = api.post("/api/student/correct", json={"paperId": paper_id})
    return resp.text, paper_id, repo


def _meta(code: str, paper: int) -> ExamMetadata:
    return ExamMetadata(
        subject_code=code,
        paper_number=paper,
        paper_variant=1,
        session_month="May/June",
        session_year=2023,
    )


def _status(sm: sessionmaker[Session], paper_id: str) -> UploadStatus:
    with sm() as session:
        return session.scalars(select(Upload.status).where(Upload.id == uuid.UUID(paper_id))).one()


def _forbid_scheme_work(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every step after the refusal point: any call to one means a refused paper cost something."""
    calls: list[str] = []

    def spy(name: str) -> object:
        def _fail(*_a: object, **_k: object) -> object:
            calls.append(name)
            raise AssertionError(f"{name} ran for a refused paper")

        return _fail

    for name in ("resolve_mark_scheme", "extract_answers", "grade_paper"):
        monkeypatch.setattr(student, name, spy(name))
    return calls


def _progress(sm: sessionmaker[Session], paper_id: str) -> tuple[str | None, str | None]:
    with sm() as session:
        row = session.get(MarkingProgress, uuid.UUID(paper_id))
        assert row is not None
        return row.stage, row.error


def test_upload_inactive_subject_fails_cleanly(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0606", active=False)
    calls = _forbid_scheme_work(monkeypatch)
    body, pid, repo = _correct(client, monkeypatch, _meta("0606", 1), pg_sessionmaker)
    assert INACTIVE_UPLOAD_MESSAGE in body
    assert '"phase": "complete"' not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    assert calls == []
    assert _progress(pg_sessionmaker, pid) == ("refused", INACTIVE_UPLOAD_MESSAGE)


@pytest.mark.parametrize(("code", "paper"), [("0610", 5), ("5070", 3)])
def test_upload_practical_paper_refused_before_any_scheme_work(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    code: str,
    paper: int,
) -> None:
    _seed_subject(pg_sessionmaker, code)
    _seed_paper(pg_sessionmaker, code, paper, practical=True)
    calls = _forbid_scheme_work(monkeypatch)
    body, pid, repo = _correct(client, monkeypatch, _meta(code, paper), pg_sessionmaker)
    assert PRACTICAL_PAPER_MESSAGE in body
    # Neutral paper-type wording: never "missing data", never "not supported yet".
    lowered = body.lower()
    assert "no mark scheme" not in lowered
    assert "isn't supported" not in lowered
    assert "can't be marked yet" not in lowered
    assert "went wrong" not in lowered
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    # The scheme was never resolved, nothing was extracted or marked.
    assert calls == []
    assert _progress(pg_sessionmaker, pid) == ("refused", PRACTICAL_PAPER_MESSAGE)


def test_upload_non_practical_paper_proceeds(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed_subject(pg_sessionmaker, "0610")
    _seed_paper(pg_sessionmaker, "0610", 6, practical=False)
    body, pid, repo = _correct(client, monkeypatch, _meta("0610", 6), pg_sessionmaker)
    assert PRACTICAL_PAPER_MESSAGE not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.complete


def test_upload_no_metadata_unchanged(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body, pid, repo = _correct(client, monkeypatch, None, pg_sessionmaker)
    assert "no longer offered" not in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.complete


def assert_nothing_held_or_charged(sm: sessionmaker[Session]) -> None:
    with sm() as session:
        jobs = session.scalars(select(UsageJob)).all()
    assert all(j.status is not UsageJobStatus.open for j in jobs)
    assert all(j.charged == 0 for j in jobs)


@pytest.mark.parametrize("refusal_source", ["scan", "scheme"])
def test_refused_upload_creates_no_hold(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    refusal_source: str,
) -> None:
    from types import SimpleNamespace

    api, user_id, _ = client
    actor = uuid.UUID(user_id)
    give(pg_sessionmaker, actor, units=10_000)
    cast("FastAPI", api.app).dependency_overrides[get_usage_meter] = lambda: enforcing_meter(
        pg_sessionmaker
    )
    _seed_subject(pg_sessionmaker, "0606", active=False)
    if refusal_source == "scheme":
        _seed_subject(pg_sessionmaker, "0610")
        scan = _meta("0610", 6)
        scheme = SimpleNamespace(metadata=_meta("0606", 1))
        monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: scheme)
    else:
        scan = _meta("0606", 1)
    body, pid, _ = _correct(client, monkeypatch, scan, pg_sessionmaker)
    assert "no longer offered" in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    jobs = jobs_for(pg_sessionmaker, actor)
    if refusal_source == "scan":
        # Refused on the scan's identity, before the subject's chain was touched: no job at all.
        assert jobs == []
    else:
        # The scheme is read under the scan's subject chain (develop's order), so a job exists:
        # it is released, never settled, and nothing is held or charged.
        assert all(j.status is UsageJobStatus.released and j.charged == 0 for j in jobs)


@pytest.mark.parametrize(
    ("scheme_code", "scheme_paper", "sentence"),
    [("0606", 1, INACTIVE_UPLOAD_MESSAGE), ("0610", 5, PRACTICAL_PAPER_MESSAGE)],
)
def test_late_refusal_from_the_scheme_charges_nothing_and_shows_the_neutral_sentence(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    scheme_code: str,
    scheme_paper: int,
    sentence: str,
) -> None:
    """The scan's subject is unreadable, so only the resolved scheme names a refused paper.

    The student's own balance is held while the scheme resolves (nothing else is known), so
    the proof is that the hold is released and nothing is charged, that no extraction or
    marking call ran, and that the student is shown the refusal sentence, never a generic
    failure.
    """
    from types import SimpleNamespace

    api, user_id, _ = client
    actor = uuid.UUID(user_id)
    give(pg_sessionmaker, actor, units=10_000)
    cast("FastAPI", api.app).dependency_overrides[get_usage_meter] = lambda: enforcing_meter(
        pg_sessionmaker
    )
    _seed_subject(pg_sessionmaker, "0606", active=False)
    _seed_subject(pg_sessionmaker, "0610")
    _seed_paper(pg_sessionmaker, "0610", 5, practical=True)
    scheme = SimpleNamespace(metadata=_meta(scheme_code, scheme_paper))
    monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: scheme)
    ran: list[str] = []

    def _spy(name: str) -> object:
        def _fail(*_a: object, **_k: object) -> object:
            ran.append(name)
            raise AssertionError(f"{name} ran for a refused paper")

        return _fail

    monkeypatch.setattr(student, "extract_answers", _spy("extract_answers"))
    monkeypatch.setattr(student, "grade_paper", _spy("grade_paper"))

    body, pid, _repo = _correct(client, monkeypatch, None, pg_sessionmaker)

    assert sentence in body
    assert "went wrong" not in body.lower()
    assert '"phase": "complete"' not in body
    assert ran == []
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    assert _progress(pg_sessionmaker, pid) == ("refused", sentence)
    jobs = jobs_for(pg_sessionmaker, actor)
    assert all(j.status is UsageJobStatus.released and j.charged == 0 for j in jobs)
    assert_nothing_held_or_charged(pg_sessionmaker)


def test_upload_refused_from_the_resolved_scheme_when_detection_is_empty(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    _seed_subject(pg_sessionmaker, "0606", active=False)
    scheme = SimpleNamespace(metadata=_meta("0606", 1))
    monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: scheme)
    body, pid, _repo = _correct(client, monkeypatch, None, pg_sessionmaker)
    assert "no longer offered" in body
    assert _status(pg_sessionmaker, pid) == UploadStatus.failed
    assert_nothing_held_or_charged(pg_sessionmaker)
