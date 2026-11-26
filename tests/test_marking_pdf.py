"""GET /api/marking/{id}/pdf: the stored scan as one PDF (redesign L6)."""

from __future__ import annotations

import io
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from lemely.core.schemas import ExamMetadata
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from lemely.db.upload_repo import StudentUploadRepository
from lemely.runtime.config import load_settings
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_settings,
    get_storage_backend,
    get_student_upload_repo,
    get_teacher_paper_repo,
)
from lemely.web.services.marking_progress import pdf_filename, scan_bytes_as_pdf
from tests.marking_fixtures import (  # noqa: F401
    pg_sessionmaker,
    seed_teacher_paper,
    seed_upload,
    seed_user,
)
from tests.storage_fakes import FakeStorageBackend

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (40, 60), "white").save(buf, format="PNG")
    return buf.getvalue()


def _two_frame_tiff() -> bytes:
    first = Image.new("RGB", (40, 60), "white")
    second = Image.new("RGB", (40, 60), "black")
    buf = io.BytesIO()
    first.save(buf, format="TIFF", save_all=True, append_images=[second])
    return buf.getvalue()


def _page_count(pdf: bytes) -> int:
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        return int(doc.page_count)


def test_pdf_passes_through() -> None:
    assert scan_bytes_as_pdf(b"%PDF-1.7 body", "application/pdf") == b"%PDF-1.7 body"


def test_pdf_magic_passes_through_whatever_the_stored_type() -> None:
    assert scan_bytes_as_pdf(b"%PDF-1.7 body", None) == b"%PDF-1.7 body"


def test_image_becomes_pdf() -> None:
    out = scan_bytes_as_pdf(_png(), "image/png")
    assert out.startswith(b"%PDF")
    assert _page_count(out) == 1


def test_multi_frame_image_becomes_one_page_per_frame() -> None:
    out = scan_bytes_as_pdf(_two_frame_tiff(), "image/tiff")
    assert out.startswith(b"%PDF")
    assert _page_count(out) == 2


def test_garbage_is_refused() -> None:
    with pytest.raises(ValueError, match="readable"):
        scan_bytes_as_pdf(b"nope", "image/png")


def test_decompression_bomb_is_refused_not_raised_raw(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pillow's bomb error is not an OSError: it must still end as the 415 sentence."""
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10)
    with pytest.raises(ValueError, match="readable"):
        scan_bytes_as_pdf(_png(), "image/png")


def test_filename() -> None:
    meta = ExamMetadata(
        subject_code="0580", paper_number=4, paper_variant=2, session_month="May/June"
    )
    assert pdf_filename(meta) == "0580-42-scan.pdf"
    assert pdf_filename(None) == "scan.pdf"


def _client(
    sm: sessionmaker[Session], storage: FakeStorageBackend, user: uuid.UUID, role: Role
) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(user), role=role.value
    )
    app.dependency_overrides[get_student_upload_repo] = lambda: StudentUploadRepository(sm)
    app.dependency_overrides[get_teacher_paper_repo] = lambda: TeacherPaperRepository(
        sm, stale_after=timedelta(minutes=15)
    )
    app.dependency_overrides[get_storage_backend] = lambda: storage
    app.dependency_overrides[get_settings] = load_settings
    return TestClient(app)


def _store(
    sm: sessionmaker[Session], storage: FakeStorageBackend, pid: uuid.UUID, data: bytes
) -> None:
    with sm() as session:
        path = session.get(Upload, pid).storage_path  # type: ignore[union-attr]
    storage.upload(load_settings().storage.bucket, path, data, None)


def test_route_downloads_own_scan_only(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    sm, storage = pg_sessionmaker, FakeStorageBackend()
    student = seed_user(sm)
    pid = seed_upload(sm, student, content_type="image/png", filename="page.png")
    _store(sm, storage, pid, _png())

    resp = _client(sm, storage, student, Role.student).get(f"/api/marking/{pid}/pdf")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/pdf"
    assert resp.headers["content-disposition"] == 'attachment; filename="scan.pdf"'
    assert resp.headers["cache-control"] == "private, no-store"
    assert resp.content.startswith(b"%PDF")
    stranger = _client(sm, storage, seed_user(sm), Role.student)
    assert stranger.get(f"/api/marking/{pid}/pdf").status_code == 404


def test_route_names_the_file_after_the_chosen_paper(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm, storage = pg_sessionmaker, FakeStorageBackend()
    student = seed_user(sm)
    pid = seed_upload(sm, student, content_type="image/png", filename="page.png")
    _store(sm, storage, pid, _png())
    StudentUploadRepository(sm).set_metadata(
        pid,
        ExamMetadata(
            subject_code="0580", paper_number=4, paper_variant=2, session_month="May/June"
        ),
    )

    resp = _client(sm, storage, student, Role.student).get(f"/api/marking/{pid}/pdf")
    assert resp.headers["content-disposition"] == 'attachment; filename="0580-42-scan.pdf"'


def test_route_serves_a_stored_pdf_unchanged(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm, storage = pg_sessionmaker, FakeStorageBackend()
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store(sm, storage, pid, b"%PDF-1.7 stored")

    resp = _client(sm, storage, student, Role.student).get(f"/api/marking/{pid}/pdf")
    assert resp.status_code == 200
    assert resp.content == b"%PDF-1.7 stored"


def test_route_teacher_downloads_own_paper(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm, storage = pg_sessionmaker, FakeStorageBackend()
    teacher = seed_user(sm, Role.teacher)
    pid = seed_teacher_paper(sm, teacher)
    with sm() as session:
        path = session.get(TeacherPaper, pid).storage_path  # type: ignore[union-attr]
    storage.upload(load_settings().storage.bucket, path, b"%PDF-1.7 teacher", None)

    resp = _client(sm, storage, teacher, Role.teacher).get(f"/api/marking/{pid}/pdf")
    assert resp.status_code == 200
    assert resp.content == b"%PDF-1.7 teacher"
    foreign = _client(sm, storage, seed_user(sm), Role.student)
    assert foreign.get(f"/api/marking/{pid}/pdf").status_code == 404


def test_route_unreadable_scan_is_415_with_a_fixed_sentence(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm, storage = pg_sessionmaker, FakeStorageBackend()
    student = seed_user(sm)
    pid = seed_upload(sm, student, content_type="image/png", filename="page.png")
    _store(sm, storage, pid, b"not an image")

    resp = _client(sm, storage, student, Role.student).get(f"/api/marking/{pid}/pdf")
    assert resp.status_code == 415
    assert resp.json() == {"detail": "The stored scan is not a readable image or PDF"}


def test_route_missing_object_is_a_plain_404(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm, storage = pg_sessionmaker, FakeStorageBackend()
    student = seed_user(sm)
    pid = seed_upload(sm, student, content_type="image/png", filename="page.png")

    resp = _client(sm, storage, student, Role.student).get(f"/api/marking/{pid}/pdf")
    assert resp.status_code == 404
    assert "uploads/" not in resp.text
