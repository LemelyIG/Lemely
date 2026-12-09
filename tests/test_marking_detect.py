"""Paper check and saved crops (redesign L6)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile as StarletteUploadFile
from structlog.testing import capture_logs

from lemely.core.object_keys import sibling_scheme_key
from lemely.core.schemas import ExamMetadata
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import UploadStatus
from lemely.db.upload_repo import StudentUploadRepository
from lemely.io import gemini
from lemely.io.gemini import GeminiClient
from lemely.io.storage import StorageObjectNotFoundError
from lemely.runtime.config import Settings, load_settings
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_catalogue_service,
    get_gemini_client,
    get_scheme_corpus_repo,
    get_settings,
    get_storage_backend,
    get_student_upload_repo,
    get_user_mirror,
)
from lemely.web.routers import marking
from lemely.web.routers import student as student_router
from lemely.web.routers.student import MARKING_RUN_STALE_AFTER
from lemely.web.services.marking_progress import parse_page_crops
from tests.marking_fixtures import pg_sessionmaker, seed_upload, seed_user  # noqa: F401
from tests.storage_fakes import FakeStorageBackend

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from sqlalchemy.orm import Session, sessionmaker

META = ExamMetadata(
    subject_code="0580",
    paper_number=4,
    paper_variant=2,
    session_month="May/June",
    session_year=2025,
)


class _Catalogue:
    def subjects(self) -> list[object]:
        subject = MagicMock()
        subject.code, subject.name = "0580", "Mathematics"
        return [subject]

    def window_refusal(
        self,
        code: str,
        month: str,
        year: int | None,
        number: int | None,
        variant: int | None,
        *,
        own_scheme: bool = False,
    ) -> str | None:
        return None


class _BoardCatalogue:
    """A catalogue of ``(code, board)`` subjects that carry a real board, as production's do."""

    def __init__(self, *subjects: tuple[str, str]) -> None:
        self._subjects = [
            SimpleNamespace(code=code, name=f"Subject {code}", board=board)
            for code, board in subjects
        ]

    def subjects(self) -> list[object]:
        return list(self._subjects)

    def window_refusal(
        self,
        code: str,
        month: str,
        year: int | None,
        number: int | None,
        variant: int | None,
        *,
        own_scheme: bool = False,
    ) -> str | None:
        return None


class _Corpus:
    def __init__(self, found: bool) -> None:
        self.found = found

    def find_for(self, metadata: ExamMetadata) -> object | None:
        return object() if self.found else None


class _Mirror:
    """Only ``get_by_id`` is read, by ``require_verified_email``."""

    def __init__(self, verified: bool) -> None:
        self.verified = verified

    def get_by_id(self, user_id: uuid.UUID) -> object:
        user = MagicMock()
        user.email_verified_at = datetime.now(UTC) if self.verified else None
        return user


def _settings(tmp_path: Path, *, key: bool) -> Settings:
    data = load_settings().model_dump()
    data["paths"]["output_dir"] = tmp_path / "out"
    if not key:
        data["gemini_api_key"] = None
        data["anthropic_api_key"] = None
    return Settings.model_validate(data)


def _client(
    sm: sessionmaker[Session],
    user: uuid.UUID,
    settings: Settings,
    storage: FakeStorageBackend,
    *,
    found: bool,
    verified: bool = True,
    catalogue: Callable[[], object] = _Catalogue,
) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_user_mirror] = lambda: _Mirror(verified)
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(user), role="student"
    )
    app.dependency_overrides[get_student_upload_repo] = lambda: StudentUploadRepository(sm)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_backend] = lambda: storage
    app.dependency_overrides[get_scheme_corpus_repo] = lambda: _Corpus(found)
    app.dependency_overrides[get_catalogue_service] = catalogue
    app.dependency_overrides[get_gemini_client] = lambda: MagicMock(spec=GeminiClient)
    return TestClient(app)


def _store_scan(
    sm: sessionmaker[Session], storage: FakeStorageBackend, settings: Settings, pid: uuid.UUID
) -> None:
    with sm() as session:
        path = session.get(Upload, pid).storage_path  # type: ignore[union-attr]
    storage.upload(settings.storage.bucket, path, b"%PDF-1.4 fake", "application/pdf")


def test_detect_runs_once_and_stores(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    calls: list[object] = []

    class FakeExtractor:
        def __init__(self, client: object) -> None: ...
        def __call__(self, path: object) -> ExamMetadata:
            calls.append(path)
            return META

    monkeypatch.setattr(marking, "ScanMetadataExtractor", FakeExtractor)
    monkeypatch.setattr(marking, "llm_key_configured", lambda *a, **k: True)
    api = _client(sm, student, settings, storage, found=True)
    first = api.post(f"/api/student/uploads/{pid}/detect").json()
    second = api.post(f"/api/student/uploads/{pid}/detect").json()
    assert first == second
    assert first["paper"]["code"] == "0580/42"
    assert first["paper"]["subjectName"] == "Mathematics"
    assert first["schemeSource"] == "official"
    assert len(calls) == 1  # second call reuses the stored metadata
    assert StudentUploadRepository(sm).get_metadata(pid) == META


def test_detect_without_a_key_is_unknown(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    body = (
        _client(sm, student, settings, storage, found=False)
        .post(f"/api/student/uploads/{pid}/detect")
        .json()
    )
    assert body == {"paper": None, "schemeSource": "unknown", "refusal": None}


def test_own_scheme_wins(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    storage.upload(
        settings.storage.bucket,
        f"uploads/{student}/{pid.hex}/mark_scheme.pdf",
        b"%PDF",
        "application/pdf",
    )
    body = (
        _client(sm, student, settings, storage, found=False)
        .post(f"/api/student/uploads/{pid}/detect")
        .json()
    )
    assert body["schemeSource"] == "own"


def test_choose_paper_sets_metadata_and_reports_missing_scheme(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    body = (
        _client(sm, student, settings, storage, found=False)
        .put(
            f"/api/student/uploads/{pid}/paper",
            json={
                "subjectCode": "0580",
                "paperNumber": 4,
                "variant": 2,
                "sessionMonth": "Oct/Nov",
                "sessionYear": 2025,
            },
        )
        .json()
    )
    assert body["paper"]["code"] == "0580/42"
    assert body["schemeSource"] == "none"
    assert StudentUploadRepository(sm).get_metadata(pid).session_month == "Oct/Nov"  # type: ignore[union-attr]


def _january_choice(code: str) -> dict[str, object]:
    return {
        "subjectCode": code,
        "paperNumber": 1,
        "variant": 2,
        "sessionMonth": "January",
        "sessionYear": 2023,
    }


def test_choose_paper_refuses_a_session_the_board_never_sits(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    """January for a Cambridge subject is a 422 and nothing is stored (PR #458 review B1)."""
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    api = _client(
        sm,
        student,
        settings,
        storage,
        found=False,
        catalogue=lambda: _BoardCatalogue(("0580", "caie")),
    )
    resp = api.put(f"/api/student/uploads/{pid}/paper", json=_january_choice("0580"))
    assert resp.status_code == 422
    assert resp.json()["detail"] == marking.SESSION_NOT_OFFERED_MESSAGE
    assert StudentUploadRepository(sm).get_metadata(pid) is None


def test_choose_paper_refuses_january_for_a_subject_the_catalogue_does_not_know(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    api = _client(sm, student, settings, storage, found=False, catalogue=_BoardCatalogue)
    resp = api.put(f"/api/student/uploads/{pid}/paper", json=_january_choice("0580"))
    assert resp.status_code == 422
    assert StudentUploadRepository(sm).get_metadata(pid) is None


def test_choose_paper_accepts_january_for_an_edexcel_subject(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    """The board decides, not the code shape: an Edexcel catalogue subject may sit January."""
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    api = _client(
        sm,
        student,
        settings,
        storage,
        found=False,
        catalogue=lambda: _BoardCatalogue(("1234", "edexcel")),
    )
    resp = api.put(f"/api/student/uploads/{pid}/paper", json=_january_choice("1234"))
    assert resp.status_code == 200
    stored = StudentUploadRepository(sm).get_metadata(pid)
    assert stored is not None
    assert stored.session_month == "January"


@pytest.mark.parametrize("month", ["May/June", "Oct/Nov", "Feb/Mar", "Specimen"])
def test_choose_paper_keeps_every_cambridge_session_for_a_cambridge_subject(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    month: str,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    api = _client(
        sm,
        student,
        settings,
        storage,
        found=False,
        catalogue=lambda: _BoardCatalogue(("0580", "caie")),
    )
    body = {**_january_choice("0580"), "sessionMonth": month}
    assert api.put(f"/api/student/uploads/{pid}/paper", json=body).status_code == 200


def test_detect_foreign_upload_404(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    pid = seed_upload(sm, seed_user(sm))
    resp = _client(sm, seed_user(sm), settings, storage, found=False).post(
        f"/api/student/uploads/{pid}/detect"
    )
    assert resp.status_code == 404


def test_choose_paper_validates(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    resp = _client(sm, student, settings, storage, found=False).put(
        f"/api/student/uploads/{pid}/paper",
        json={"subjectCode": "58", "paperNumber": 4, "variant": 2, "sessionMonth": "May/June"},
    )
    assert resp.status_code == 422


def test_upload_saves_crops_and_page_count(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    crops = [
        {"page": 1, "corners": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]], "rotation": 90}
    ]
    api = _client(sm, student, settings, storage, found=False)
    resp = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
        data={"crops": json.dumps(crops)},
    )
    assert resp.status_code == 200, resp.text
    with sm() as session:
        row = session.get(Upload, uuid.UUID(resp.json()["paperId"]))
        assert row is not None and row.page_crops == crops and row.page_count == 1


def test_upload_refuses_bad_crops(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    api = _client(sm, seed_user(sm), settings, storage, found=False)
    resp = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
        data={"crops": json.dumps([{"page": 1, "corners": [[2, 0], [1, 0], [1, 1], [0, 1]]}])},
    )
    assert resp.status_code == 422


def test_parse_page_crops() -> None:
    assert parse_page_crops(None) == []
    assert parse_page_crops("") == []
    with pytest.raises(ValueError, match="crops"):
        parse_page_crops("{not json")


def test_upload_refuses_bad_crops_before_storing_anything(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    api = _client(sm, seed_user(sm), settings, storage, found=False)
    resp = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
        data={"crops": "{not json"},
    )
    assert resp.status_code == 422
    assert storage._objects == {}


def test_detect_runs_under_the_marking_cost_key(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Detection and marking lines for one paper add up by ``upload:{id}``."""
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    seen: list[str | None] = []

    class FakeExtractor:
        def __init__(self, client: object) -> None: ...
        def __call__(self, path: object) -> ExamMetadata:
            seen.append(gemini._script_key.get())
            return META

    monkeypatch.setattr(marking, "ScanMetadataExtractor", FakeExtractor)
    monkeypatch.setattr(marking, "llm_key_configured", lambda *a, **k: True)
    _client(sm, student, settings, storage, found=True).post(f"/api/student/uploads/{pid}/detect")
    assert seen == [f"upload:{pid}"]


def test_a_failed_detection_is_unknown_and_never_leaks_its_error(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)

    class BrokenExtractor:
        def __init__(self, client: object) -> None: ...
        def __call__(self, path: object) -> ExamMetadata:
            raise RuntimeError("SELECT secret FROM users WHERE token='abc'")

    monkeypatch.setattr(marking, "ScanMetadataExtractor", BrokenExtractor)
    monkeypatch.setattr(marking, "llm_key_configured", lambda *a, **k: True)
    resp = _client(sm, student, settings, storage, found=False).post(
        f"/api/student/uploads/{pid}/detect"
    )
    assert resp.status_code == 200
    assert resp.json() == {"paper": None, "schemeSource": "unknown", "refusal": None}
    assert "secret" not in resp.text
    assert StudentUploadRepository(sm).get_metadata(pid) is None


CHOSEN = ExamMetadata(
    subject_code="0580",
    paper_number=2,
    paper_variant=3,
    session_month="Oct/Nov",
    session_year=2024,
)
CHOICE_BODY = {
    "subjectCode": "0580",
    "paperNumber": 2,
    "variant": 3,
    "sessionMonth": "Oct/Nov",
    "sessionYear": 2024,
}
SECRET = "bucket secret"


class _FailingStorage(FakeStorageBackend):
    """A backend whose reads of keys ending in ``suffix`` fail with a leaky message."""

    def __init__(self, suffix: str) -> None:
        super().__init__()
        self.suffix = suffix

    def download(self, bucket: str, object_path: str) -> bytes:
        if object_path.endswith(self.suffix):
            raise RuntimeError(SECRET)
        return super().download(bucket, object_path)


def _store_raw_metadata(sm: sessionmaker[Session], pid: uuid.UUID, raw: dict[str, object]) -> None:
    with sm.begin() as session:
        session.get(Upload, pid).metadata_json = raw  # type: ignore[union-attr]


def _crop(page: int) -> dict[str, object]:
    return {"page": page, "corners": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]}


def _never_called(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    calls: list[object] = []

    class Extractor:
        def __init__(self, client: object) -> None: ...
        def __call__(self, path: object) -> ExamMetadata:
            calls.append(path)
            return META

    monkeypatch.setattr(marking, "ScanMetadataExtractor", Extractor)
    monkeypatch.setattr(marking, "llm_key_configured", lambda *a, **k: True)
    return calls


def test_choose_paper_foreign_upload_404(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    pid = seed_upload(sm, seed_user(sm))
    resp = _client(sm, seed_user(sm), settings, storage, found=False).put(
        f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY
    )
    assert resp.status_code == 404
    assert StudentUploadRepository(sm).get_metadata(pid) is None


def test_a_late_detection_never_overwrites_the_students_choice(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)

    class SlowExtractor:
        def __init__(self, client: object) -> None: ...
        def __call__(self, path: object) -> ExamMetadata:
            # The student answers "No, change it" while the model is still reading.
            StudentUploadRepository(sm).set_metadata(pid, CHOSEN)
            return META

    monkeypatch.setattr(marking, "ScanMetadataExtractor", SlowExtractor)
    monkeypatch.setattr(marking, "llm_key_configured", lambda *a, **k: True)
    body = (
        _client(sm, student, settings, storage, found=True)
        .post(f"/api/student/uploads/{pid}/detect")
        .json()
    )
    assert body["paper"]["code"] == "0580/23"
    assert StudentUploadRepository(sm).get_metadata(pid) == CHOSEN


def test_detect_is_refused_while_the_paper_is_being_marked(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.processing)
    _store_scan(sm, storage, settings, pid)
    calls = _never_called(monkeypatch)
    resp = _client(sm, student, settings, storage, found=True).post(
        f"/api/student/uploads/{pid}/detect"
    )
    assert resp.status_code == 409
    assert calls == []
    assert StudentUploadRepository(sm).get_metadata(pid) is None


def test_choose_paper_is_refused_while_the_paper_is_being_marked(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.processing)
    resp = _client(sm, student, settings, storage, found=False).put(
        f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY
    )
    assert resp.status_code == 409
    assert StudentUploadRepository(sm).get_metadata(pid) is None


def test_invalid_stored_metadata_reads_as_none(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_raw_metadata(sm, pid, {"subject_code": "not a code"})
    detail = StudentUploadRepository(sm).get_detail(user_id=str(student), upload_id=str(pid))
    assert detail is not None and detail.metadata is None


def test_detect_with_invalid_stored_metadata_is_unknown_not_a_500(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    _store_raw_metadata(sm, pid, {"subject_code": "not a code"})
    resp = _client(sm, student, settings, storage, found=False).post(
        f"/api/student/uploads/{pid}/detect"
    )
    assert resp.status_code == 200
    assert resp.json() == {"paper": None, "schemeSource": "unknown", "refusal": None}


def test_detect_replaces_invalid_stored_metadata(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    _store_raw_metadata(sm, pid, {"subject_code": "not a code"})
    calls = _never_called(monkeypatch)
    body = (
        _client(sm, student, settings, storage, found=True)
        .post(f"/api/student/uploads/{pid}/detect")
        .json()
    )
    assert body["paper"]["code"] == "0580/42"
    assert len(calls) == 1
    assert StudentUploadRepository(sm).get_metadata(pid) == META


def test_choose_paper_replaces_invalid_stored_metadata(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_raw_metadata(sm, pid, {"subject_code": "not a code"})
    resp = _client(sm, student, settings, storage, found=False).put(
        f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY
    )
    assert resp.status_code == 200
    assert StudentUploadRepository(sm).get_metadata(pid) == CHOSEN


def test_a_scan_download_failure_is_unknown_and_never_leaks_its_error(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm, settings = pg_sessionmaker, _settings(tmp_path, key=True)
    storage = _FailingStorage("scan.pdf")
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    calls = _never_called(monkeypatch)
    resp = _client(sm, student, settings, storage, found=True).post(
        f"/api/student/uploads/{pid}/detect"
    )
    assert resp.status_code == 200
    assert resp.json() == {"paper": None, "schemeSource": "unknown", "refusal": None}
    assert SECRET not in resp.text
    assert calls == []


def test_a_scheme_lookup_failure_is_unknown_and_never_leaks_its_error(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, settings = pg_sessionmaker, _settings(tmp_path, key=False)
    storage = _FailingStorage("mark_scheme.pdf")
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    resp = _client(sm, student, settings, storage, found=True).put(
        f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY
    )
    assert resp.status_code == 200
    assert resp.json()["paper"]["code"] == "0580/23"
    assert resp.json()["schemeSource"] == "unknown"
    assert SECRET not in resp.text


def test_parse_page_crops_refuses_duplicate_pages() -> None:
    with pytest.raises(ValueError, match="unique"):
        parse_page_crops(json.dumps([_crop(1), _crop(2), _crop(1)]))


def test_parse_page_crops_bounds_the_page_number_by_the_page_cap() -> None:
    assert [c.page for c in parse_page_crops(json.dumps([_crop(60)]))] == [60]
    with pytest.raises(ValueError, match="crops"):
        parse_page_crops(json.dumps([_crop(61)]))


def test_parse_page_crops_refuses_more_than_the_page_cap() -> None:
    # Pages 1..60 plus one repeat: the length cap names the problem, not the repeat.
    too_many = [_crop(page) for page in range(1, 61)] + [_crop(1)]
    with pytest.raises(ValueError, match="Too many crops"):
        parse_page_crops(json.dumps(too_many))
    assert len(parse_page_crops(json.dumps([_crop(page) for page in range(1, 61)]))) == 60


@pytest.mark.parametrize(
    "crops",
    [
        [_crop(1), _crop(1)],
        [_crop(61)],
        [_crop(page) for page in range(1, 61)] + [_crop(1)],
    ],
    ids=["duplicate-pages", "page-over-cap", "more-than-cap"],
)
def test_upload_refuses_crops_that_do_not_describe_a_paper(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    crops: list[dict[str, object]],
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    resp = _client(sm, seed_user(sm), settings, storage, found=False).post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
        data={"crops": json.dumps(crops)},
    )
    assert resp.status_code == 422
    assert storage._objects == {}


# ---------------------------------------------------------------------------
# A run that died is not "being marked" (fix round 2)
# ---------------------------------------------------------------------------


def _age_upload(sm: sessionmaker[Session], pid: uuid.UUID, by: timedelta) -> datetime:
    """Move the row's run clock ``by`` into the past; return the stored value."""
    moment = datetime.now(UTC) - by
    with sm.begin() as session:
        session.execute(sa.update(Upload).where(Upload.id == pid).values(updated_at=moment))
    return _clock(sm, pid)


def _clock(sm: sessionmaker[Session], pid: uuid.UUID) -> datetime:
    with sm() as session:
        return session.execute(sa.select(Upload.updated_at).where(Upload.id == pid)).scalar_one()


def _stale_processing(sm: sessionmaker[Session], student: uuid.UUID) -> uuid.UUID:
    pid = seed_upload(sm, student, status=UploadStatus.processing)
    _age_upload(sm, pid, MARKING_RUN_STALE_AFTER + timedelta(minutes=1))
    return pid


def test_the_lost_rule_has_one_definition() -> None:
    from lemely.web.routers.student import marking_run_is_lost

    now = datetime.now(UTC)
    processing, pending = UploadStatus.processing, UploadStatus.pending
    assert not marking_run_is_lost(processing, now - MARKING_RUN_STALE_AFTER, now=now)
    assert marking_run_is_lost(
        processing, now - MARKING_RUN_STALE_AFTER - timedelta(seconds=1), now=now
    )
    assert not marking_run_is_lost(processing, now, now=now)
    assert not marking_run_is_lost(pending, now - timedelta(days=1), now=now)


def test_every_reader_judges_a_run_lost_by_the_same_rule(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Narrow the one window and the progress routes, the run DTO and the 409 all follow."""
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    owner = seed_user(sm)
    pid = seed_upload(sm, owner, status=UploadStatus.processing)
    _age_upload(sm, pid, timedelta(minutes=10))
    api = _client(sm, owner, settings, storage, found=False)
    auth = AuthContext(user_id=str(owner), role="student")
    repo = StudentUploadRepository(sm)
    url = f"/api/student/uploads/{pid}/paper"

    assert marking.resolve_paper(str(pid), auth, repo, MagicMock()).lost is False
    assert api.put(url, json=CHOICE_BODY).status_code == 409

    monkeypatch.setattr(student_router, "MARKING_RUN_STALE_AFTER", timedelta(minutes=5))
    assert marking.resolve_paper(str(pid), auth, repo, MagicMock()).lost is True
    run = repo.get_run(user_id=str(owner), upload_id=str(pid))
    assert run is not None
    assert student_router._run_dto(run).stale is True
    assert api.put(url, json=CHOICE_BODY).status_code == 200
    # The choice ended the lost run: the paper now reads as stopped, not as a run to recover.
    ended = repo.get_run(user_id=str(owner), upload_id=str(pid))
    assert ended is not None
    assert (ended.status, student_router._run_dto(ended).stale) == (UploadStatus.failed, False)


def test_detect_on_a_stale_processing_row_runs_and_stores(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = _stale_processing(sm, student)
    _store_scan(sm, storage, settings, pid)
    calls = _never_called(monkeypatch)
    resp = _client(sm, student, settings, storage, found=True).post(
        f"/api/student/uploads/{pid}/detect"
    )
    assert resp.status_code == 200
    assert len(calls) == 1
    assert StudentUploadRepository(sm).get_metadata(pid) == META


def test_choose_paper_on_a_stale_processing_row_is_allowed(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = _stale_processing(sm, student)
    resp = _client(sm, student, settings, storage, found=False).put(
        f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY
    )
    assert resp.status_code == 200
    assert StudentUploadRepository(sm).get_metadata(pid) == CHOSEN


def test_a_run_still_inside_the_stale_window_is_refused(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.processing)
    _age_upload(sm, pid, MARKING_RUN_STALE_AFTER - timedelta(minutes=1))
    _store_scan(sm, storage, settings, pid)
    calls = _never_called(monkeypatch)
    api = _client(sm, student, settings, storage, found=True)
    assert api.post(f"/api/student/uploads/{pid}/detect").status_code == 409
    assert api.put(f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY).status_code == 409
    assert calls == []
    assert StudentUploadRepository(sm).get_metadata(pid) is None


def test_a_paper_check_on_a_stale_row_does_not_make_the_run_read_as_live(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``updated_at`` is the run's start clock: a metadata write must not restart it.

    Both writes (detect, choose) on a stale row leave the clock where it was, so neither
    makes the run read as live and the next paper check is not refused for 20 more minutes.
    A choice also ends the lost run (``failed``, no token): see
    ``tests/test_upload_run_fence_followups.py``.
    """
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = _stale_processing(sm, student)
    _store_scan(sm, storage, settings, pid)
    _never_called(monkeypatch)
    api = _client(sm, student, settings, storage, found=True)
    before = _clock(sm, pid)

    assert api.post(f"/api/student/uploads/{pid}/detect").status_code == 200
    assert _clock(sm, pid) == before
    assert api.put(f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY).status_code == 200
    assert _clock(sm, pid) == before
    # The run is over, so the student can change the paper again, and it never reads as live.
    assert api.put(f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY).status_code == 200
    resolved = marking.resolve_paper(
        str(pid),
        AuthContext(user_id=str(student), role="student"),
        StudentUploadRepository(sm),
        MagicMock(),
    )
    assert (resolved.status, resolved.lost) == (UploadStatus.failed, False)
    assert _clock(sm, pid) == before


def test_get_metadata_reads_an_invalid_row_as_none(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    _store_raw_metadata(sm, pid, {"subject_code": "not a code"})
    assert StudentUploadRepository(sm).get_metadata(pid) is None


def _invalid_events(logs: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
    return [e for e in logs if e["event"] == "stored_scan_metadata_invalid"]


def test_the_progress_poll_does_not_log_an_invalid_stored_exam_each_time(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """``resolve_paper`` runs every second per open stream: it stays quiet."""
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_raw_metadata(sm, pid, {"subject_code": "not a code"})
    auth = AuthContext(user_id=str(student), role="student")
    with capture_logs() as logs:
        for _ in range(3):
            marking.resolve_paper(str(pid), auth, StudentUploadRepository(sm), MagicMock())
    assert _invalid_events(logs) == []


def test_an_invalid_stored_exam_is_logged_once_by_detect_and_by_choose(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    api = _client(sm, student, settings, storage, found=True)
    _never_called(monkeypatch)

    detected = seed_upload(sm, student)
    _store_scan(sm, storage, settings, detected)
    _store_raw_metadata(sm, detected, {"subject_code": "not a code"})
    with capture_logs() as logs:
        assert api.post(f"/api/student/uploads/{detected}/detect").status_code == 200
    assert len(_invalid_events(logs)) == 1

    chosen = seed_upload(sm, student)
    _store_raw_metadata(sm, chosen, {"subject_code": "not a code"})
    with capture_logs() as logs:
        assert api.put(f"/api/student/uploads/{chosen}/paper", json=CHOICE_BODY).status_code == 200
    assert len(_invalid_events(logs)) == 1


# ---------------------------------------------------------------------------
# A retried run is live from its own start (fix round 3)
# ---------------------------------------------------------------------------


def _restart_run(sm: sessionmaker[Session], pid: uuid.UUID) -> None:
    """A run superseding a dead one: its claim writes ``processing`` and restamps the clock."""
    claim = StudentUploadRepository(sm).claim_run(pid, stale_after=MARKING_RUN_STALE_AFTER)
    assert claim is not None


def test_a_retried_run_reads_as_live_from_its_own_start(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The dead run left the row ``processing``; the retry's claim writes the same status again.

    That write must still restamp the run clock, or the new run is judged lost from its
    first second and the paper check's 409 stops protecting it.
    """
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = _stale_processing(sm, student)
    _store_scan(sm, storage, settings, pid)
    calls = _never_called(monkeypatch)
    api = _client(sm, student, settings, storage, found=True)
    auth = AuthContext(user_id=str(student), role="student")
    repo = StudentUploadRepository(sm)
    before = _clock(sm, pid)

    # Lost before the retry: the paper check is allowed.
    assert marking.resolve_paper(str(pid), auth, repo, MagicMock()).lost is True
    _restart_run(sm, pid)

    assert _clock(sm, pid) > before
    assert marking.resolve_paper(str(pid), auth, repo, MagicMock()).lost is False
    run = repo.get_run(user_id=str(student), upload_id=str(pid))
    assert run is not None
    assert student_router._run_dto(run).stale is False
    # Inside the window the retry is protected.
    assert api.post(f"/api/student/uploads/{pid}/detect").status_code == 409
    assert api.put(f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY).status_code == 409
    assert calls == []
    assert repo.get_metadata(pid) is None

    # And once the retry itself is past the window, it is lost like any other run.
    _age_upload(sm, pid, MARKING_RUN_STALE_AFTER + timedelta(minutes=1))
    assert api.put(f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY).status_code == 200
    assert repo.get_metadata(pid) == CHOSEN


def test_set_metadata_skips_a_soft_deleted_upload(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    with sm.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == pid).values(deleted_at=datetime.now(UTC))
        )
    StudentUploadRepository(sm).set_metadata(pid, META)
    with sm() as session:
        stored = session.execute(
            sa.select(Upload.metadata_json).where(Upload.id == pid),
            execution_options={"include_deleted": True},
        ).scalar_one()
    assert stored is None


def test_detect_and_choose_need_a_verified_email(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Detection spends the model; it carries the same soft gate as ``/student/correct``."""
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    calls = _never_called(monkeypatch)
    api = _client(sm, student, settings, storage, found=True, verified=False)
    detect = api.post(f"/api/student/uploads/{pid}/detect")
    choose = api.put(f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY)
    assert (detect.status_code, choose.status_code) == (403, 403)
    assert detect.json()["detail"] == {"code": "email_unverified"}
    assert calls == []
    assert StudentUploadRepository(sm).get_metadata(pid) is None


def test_detect_and_choose_are_refused_on_a_marked_paper(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.complete)
    _store_scan(sm, storage, settings, pid)
    calls = _never_called(monkeypatch)
    api = _client(sm, student, settings, storage, found=True)
    assert api.post(f"/api/student/uploads/{pid}/detect").status_code == 409
    assert api.put(f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY).status_code == 409
    assert calls == []
    assert StudentUploadRepository(sm).get_metadata(pid) is None


def test_set_metadata_if_unset_skips_a_soft_deleted_upload(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    with sm.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == pid).values(deleted_at=datetime.now(UTC))
        )
    assert StudentUploadRepository(sm).set_metadata_if_unset(pid, META) is False
    with sm() as session:
        stored = session.execute(
            sa.select(Upload.metadata_json).where(Upload.id == pid),
            execution_options={"include_deleted": True},
        ).scalar_one()
    assert stored is None


def test_a_mark_scheme_attaches_to_the_existing_upload(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No second upload, no model call, and the student's changed paper stands."""
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=True)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    calls = _never_called(monkeypatch)
    api = _client(sm, student, settings, storage, found=False)
    assert api.put(f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY).status_code == 200
    chosen = StudentUploadRepository(sm).get_metadata(pid)
    resp = api.put(
        f"/api/student/uploads/{pid}/mark-scheme",
        files={"mark_scheme": ("ms.pdf", b"%PDF-1.4 scheme", "application/pdf")},
    )
    assert resp.status_code == 200
    assert resp.json()["schemeSource"] == "own"
    assert StudentUploadRepository(sm).get_metadata(pid) == chosen
    with sm() as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(Upload)) == 1
        path = session.get(Upload, pid).storage_path  # type: ignore[union-attr]
    stored = storage.download(settings.storage.bucket, sibling_scheme_key(path))
    assert stored == b"%PDF-1.4 scheme"
    assert calls == []


def test_a_mark_scheme_is_refused_for_a_foreign_or_marked_paper(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    owner, other = seed_user(sm), seed_user(sm)
    marked = seed_upload(sm, owner, status=UploadStatus.complete)
    files = {"mark_scheme": ("ms.pdf", b"%PDF-1.4 scheme", "application/pdf")}
    url = f"/api/student/uploads/{marked}/mark-scheme"
    assert (
        _client(sm, owner, settings, storage, found=False).put(url, files=files).status_code == 409
    )
    assert (
        _client(sm, other, settings, storage, found=False).put(url, files=files).status_code == 404
    )


# --- the mark-scheme attach endpoint: gates, content check, size bound, replacement ---

_SCHEME_PDF = b"%PDF-1.4 scheme"


def _scheme_put(
    api: TestClient, pid: uuid.UUID, data: bytes, content_type: str = "application/pdf"
):
    return api.put(
        f"/api/student/uploads/{pid}/mark-scheme",
        files={"mark_scheme": ("ms.pdf", data, content_type)},
    )


def _scheme_key(sm: sessionmaker[Session], pid: uuid.UUID) -> str:
    with sm() as session:
        return sibling_scheme_key(session.get(Upload, pid).storage_path)  # type: ignore[union-attr]


def test_a_mark_scheme_needs_a_verified_email(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    api = _client(sm, student, settings, storage, found=False, verified=False)
    resp = _scheme_put(api, pid, _SCHEME_PDF)
    assert resp.status_code == 403
    assert resp.json()["detail"] == {"code": "email_unverified"}
    with pytest.raises(StorageObjectNotFoundError):
        storage.download(settings.storage.bucket, _scheme_key(sm, pid))


@pytest.mark.parametrize(
    ("data", "declared"),
    [
        (b"<html><script>alert(1)</script></html>", "application/pdf"),
        (b"\x89PNG\r\n\x1a\n" + b"0" * 32, "application/pdf"),
        (b"MZ\x90\x00 not a pdf", "application/pdf"),
        (b"", "application/pdf"),
    ],
)
def test_a_mark_scheme_must_be_a_pdf_by_its_bytes_not_its_declared_type(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    data: bytes,
    declared: str,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    resp = _scheme_put(_client(sm, student, settings, storage, found=False), pid, data, declared)
    assert resp.status_code == 415
    with pytest.raises(StorageObjectNotFoundError):
        storage.download(settings.storage.bucket, _scheme_key(sm, pid))


def test_a_mark_scheme_over_the_cap_is_refused_and_never_read_whole(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    monkeypatch.setattr(marking, "MAX_UPLOAD_BYTES", 32)
    reads: list[int | None] = []
    real_read = StarletteUploadFile.read

    async def spy(self: object, size: int = -1) -> bytes:
        reads.append(size)
        return await real_read(self, size)  # type: ignore[arg-type]

    monkeypatch.setattr(StarletteUploadFile, "read", spy)
    api = _client(sm, student, settings, storage, found=False)
    assert _scheme_put(api, pid, b"%PDF-" + b"0" * 64).status_code == 413
    assert reads, "the body was never read through the bounded reader"
    assert all(size is not None and 0 < size <= 33 for size in reads)
    with pytest.raises(StorageObjectNotFoundError):
        storage.download(settings.storage.bucket, _scheme_key(sm, pid))
    assert _scheme_put(api, pid, b"%PDF-" + b"0" * 27).status_code == 200  # exactly the cap


def test_a_mark_scheme_is_refused_while_the_paper_is_being_marked(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.processing)
    resp = _scheme_put(_client(sm, student, settings, storage, found=False), pid, _SCHEME_PDF)
    assert resp.status_code == 409
    with pytest.raises(StorageObjectNotFoundError):
        storage.download(settings.storage.bucket, _scheme_key(sm, pid))


def test_a_mark_scheme_sent_again_replaces_the_first(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    """Storage is create-only, so a repeat send must clear the key first or it is a 500."""
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    api = _client(sm, student, settings, storage, found=False)
    assert _scheme_put(api, pid, b"%PDF-1.4 first").status_code == 200
    assert _scheme_put(api, pid, b"%PDF-1.4 second").status_code == 200
    assert storage.download(settings.storage.bucket, _scheme_key(sm, pid)) == b"%PDF-1.4 second"
