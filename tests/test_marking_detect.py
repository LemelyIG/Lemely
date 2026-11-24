"""Paper check and saved crops (redesign L6)."""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from lemely.core.schemas import ExamMetadata
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import UploadStatus
from lemely.db.upload_repo import StudentUploadRepository
from lemely.io import gemini
from lemely.io.gemini import GeminiClient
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
)
from lemely.web.routers import marking
from lemely.web.services.marking_progress import parse_page_crops
from tests.marking_fixtures import pg_sessionmaker, seed_upload, seed_user  # noqa: F401
from tests.storage_fakes import FakeStorageBackend

if TYPE_CHECKING:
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


class _Corpus:
    def __init__(self, found: bool) -> None:
        self.found = found

    def find_for(self, metadata: ExamMetadata) -> object | None:
        return object() if self.found else None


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
) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(user), role="student"
    )
    app.dependency_overrides[get_student_upload_repo] = lambda: StudentUploadRepository(sm)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_backend] = lambda: storage
    app.dependency_overrides[get_scheme_corpus_repo] = lambda: _Corpus(found)
    app.dependency_overrides[get_catalogue_service] = _Catalogue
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
    assert body == {"paper": None, "schemeSource": "unknown"}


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
    assert resp.json() == {"paper": None, "schemeSource": "unknown"}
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
    assert resp.json() == {"paper": None, "schemeSource": "unknown"}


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
    assert resp.json() == {"paper": None, "schemeSource": "unknown"}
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
