# ruff: noqa: F811
"""The paper check refuses a paper outside the subject's window with its own sentence (L3)."""

from __future__ import annotations

from datetime import date
from typing import TYPE_CHECKING, cast

import pytest

from lemely.core import coverage_window as cw
from lemely.core.schemas import ExamMetadata
from lemely.db.catalogue_repo import CatalogueService
from lemely.web.deps import get_catalogue_service
from lemely.web.routers import marking
from tests.marking_fixtures import pg_sessionmaker, seed_upload, seed_user  # noqa: F401
from tests.storage_fakes import FakeStorageBackend
from tests.test_inactive_subject_upload import _seed_subject
from tests.test_marking_detect import _client, _settings, _store_scan

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

TODAY = date(2026, 12, 8)
#: 0580 marks from 2016 (T0.3a), so its too-old sentence names 2016.
TOO_OLD_SENTENCE = cw.too_old_message(cw.first_year("0580"))
TOO_OLD = ("May/June", 2015, TOO_OLD_SENTENCE)
TOO_NEW = ("Oct/Nov", 2026, cw.PAPER_TOO_NEW_MESSAGE)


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


# -- the student's paper check ---------------------------------------------------------------


def _check_client(
    sm: sessionmaker[Session], tmp_path: Path
) -> tuple[TestClient, uuid.UUID, uuid.UUID]:
    storage, settings = FakeStorageBackend(), _settings(tmp_path, key=True)
    student_id = seed_user(sm)
    pid = seed_upload(sm, student_id)
    _store_scan(sm, storage, settings, pid)
    api = _client(sm, student_id, settings, storage, found=True)
    cast("FastAPI", api.app).dependency_overrides[get_catalogue_service] = lambda: CatalogueService(
        sm
    )
    return api, student_id, pid


@pytest.mark.parametrize(("month", "year", "sentence"), [TOO_OLD, TOO_NEW])
def test_choosing_a_paper_outside_the_window_is_refused_with_its_own_sentence(
    pg_sessionmaker: sessionmaker[Session], tmp_path: Path, month: str, year: int, sentence: str
) -> None:
    _seed_subject(pg_sessionmaker, "0580")
    api, _student, pid = _check_client(pg_sessionmaker, tmp_path)
    body = api.put(
        f"/api/student/uploads/{pid}/paper",
        json={
            "subjectCode": "0580",
            "paperNumber": 4,
            "variant": 1,
            "sessionMonth": month,
            "sessionYear": year,
        },
    ).json()
    assert body["refusal"] == sentence
    assert body["paper"]["sessionYear"] == year
    assert "no mark scheme" not in sentence.lower()


def test_choosing_a_paper_inside_the_window_carries_no_refusal(
    pg_sessionmaker: sessionmaker[Session], tmp_path: Path
) -> None:
    _seed_subject(pg_sessionmaker, "0580")
    api, _student, pid = _check_client(pg_sessionmaker, tmp_path)
    body = api.put(
        f"/api/student/uploads/{pid}/paper",
        json={
            "subjectCode": "0580",
            "paperNumber": 4,
            "variant": 1,
            "sessionMonth": "May/June",
            "sessionYear": 2024,
        },
    ).json()
    assert body["refusal"] is None


@pytest.mark.parametrize(("variant", "sentence"), [(1, cw.PAPER_TOO_NEW_MESSAGE), (2, None)])
def test_a_paper_no_source_has_is_refused_by_its_variant_on_the_check_screen(
    pg_sessionmaker: sessionmaker[Session], tmp_path: Path, variant: int, sentence: str | None
) -> None:
    # Owner decision 128: 0580 May/June 2026 paper 41 has no mark scheme anywhere.
    _seed_subject(pg_sessionmaker, "0580")
    api, _student, pid = _check_client(pg_sessionmaker, tmp_path)
    body = api.put(
        f"/api/student/uploads/{pid}/paper",
        json={
            "subjectCode": "0580",
            "paperNumber": 4,
            "variant": variant,
            "sessionMonth": "May/June",
            "sessionYear": 2026,
        },
    ).json()
    assert body["refusal"] == sentence


@pytest.mark.parametrize(("month", "year", "sentence"), [TOO_OLD, TOO_NEW])
def test_a_detected_paper_outside_the_window_is_refused_on_the_check_screen(
    pg_sessionmaker: sessionmaker[Session],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    month: str,
    year: int,
    sentence: str,
) -> None:
    _seed_subject(pg_sessionmaker, "0580")
    api, _student, pid = _check_client(pg_sessionmaker, tmp_path)
    found = _meta(month, year)

    class _Reads:
        def __init__(self, _c: object) -> None: ...

        def __call__(self, _p: object) -> ExamMetadata:
            return found

    monkeypatch.setattr(marking, "ScanMetadataExtractor", _Reads)
    monkeypatch.setattr(marking, "llm_key_configured", lambda *a, **k: True)
    body = api.post(f"/api/student/uploads/{pid}/detect").json()
    assert body["refusal"] == sentence
    # A second read comes from the stored exam and says the same.
    assert api.post(f"/api/student/uploads/{pid}/detect").json()["refusal"] == sentence


def test_an_unread_scan_has_no_refusal(
    pg_sessionmaker: sessionmaker[Session], tmp_path: Path
) -> None:
    storage, settings = FakeStorageBackend(), _settings(tmp_path, key=False)
    student_id = seed_user(pg_sessionmaker)
    pid = seed_upload(pg_sessionmaker, student_id)
    _store_scan(pg_sessionmaker, storage, settings, pid)
    api = _client(pg_sessionmaker, student_id, settings, storage, found=False)
    cast("FastAPI", api.app).dependency_overrides[get_catalogue_service] = lambda: CatalogueService(
        pg_sessionmaker
    )
    body = api.post(f"/api/student/uploads/{pid}/detect").json()
    assert body == {"paper": None, "schemeSource": "unknown", "refusal": None}


def _attach_scheme(api: TestClient, pid: uuid.UUID) -> dict[str, object]:
    return api.put(
        f"/api/student/uploads/{pid}/mark-scheme",
        files={"mark_scheme": ("ms.pdf", b"%PDF-1.4 scheme", "application/pdf")},
    ).json()


def test_attaching_your_own_scheme_to_a_pre_2016_paper_lifts_the_too_old_refusal(
    pg_sessionmaker: sessionmaker[Session], tmp_path: Path
) -> None:
    # Owner decision 147: a student's own scheme is marked against whatever year the paper is.
    from lemely.db.upload_repo import StudentUploadRepository

    _seed_subject(pg_sessionmaker, "0580")
    api, _student, pid = _check_client(pg_sessionmaker, tmp_path)
    assert StudentUploadRepository(pg_sessionmaker).set_metadata_if_unset(
        pid, _meta("May/June", 2015)
    )
    body = _attach_scheme(api, pid)
    assert body["schemeSource"] == "own"
    assert body["refusal"] is None


def test_choosing_a_pre_2016_paper_after_attaching_your_own_scheme_is_not_refused(
    pg_sessionmaker: sessionmaker[Session], tmp_path: Path
) -> None:
    _seed_subject(pg_sessionmaker, "0580")
    api, _student, pid = _check_client(pg_sessionmaker, tmp_path)
    _attach_scheme(api, pid)
    choice = {
        "subjectCode": "0580",
        "paperNumber": 4,
        "variant": 1,
        "sessionMonth": "May/June",
        "sessionYear": 2015,
    }
    body = api.put(f"/api/student/uploads/{pid}/paper", json=choice).json()
    assert body["schemeSource"] == "own"
    assert body["refusal"] is None


def test_a_pre_2016_paper_with_no_scheme_of_your_own_is_still_refused(
    pg_sessionmaker: sessionmaker[Session], tmp_path: Path
) -> None:
    _seed_subject(pg_sessionmaker, "0580")
    api, _student, pid = _check_client(pg_sessionmaker, tmp_path)
    choice = {
        "subjectCode": "0580",
        "paperNumber": 4,
        "variant": 1,
        "sessionMonth": "May/June",
        "sessionYear": 2015,
    }
    body = api.put(f"/api/student/uploads/{pid}/paper", json=choice).json()
    assert body["schemeSource"] != "own"
    assert body["refusal"] == TOO_OLD_SENTENCE


def test_your_own_scheme_does_not_lift_the_too_new_refusal(
    pg_sessionmaker: sessionmaker[Session], tmp_path: Path
) -> None:
    from lemely.db.upload_repo import StudentUploadRepository

    _seed_subject(pg_sessionmaker, "0580")
    api, _student, pid = _check_client(pg_sessionmaker, tmp_path)
    assert StudentUploadRepository(pg_sessionmaker).set_metadata_if_unset(
        pid, _meta("Oct/Nov", 2026)
    )
    body = _attach_scheme(api, pid)
    assert body["schemeSource"] == "own"
    assert body["refusal"] == cw.PAPER_TOO_NEW_MESSAGE
