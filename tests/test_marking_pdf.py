"""GET /api/marking/{id}/pdf: the stored scan as one PDF (redesign L6)."""

from __future__ import annotations

import io
import math
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image, PngImagePlugin, TiffImagePlugin

from lemely.core.schemas import ExamMetadata
from lemely.db.models.attempts import Upload
from lemely.db.models.enums import Role
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.teacher_paper_repo import TeacherPaperRepository
from lemely.db.upload_repo import StudentUploadRepository
from lemely.io import _scan_common, scan_render
from lemely.io.scan_limits import MAX_PAGE_PX, ScanRejectedError
from lemely.io.scan_render import image_scan_as_pdf
from lemely.runtime import sandbox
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
from lemely.web.routers import marking
from lemely.web.services.marking_progress import (
    SCAN_PDF_TARGET,
    pdf_filename,
    scan_bytes_as_pdf,
)
from tests.marking_fixtures import (  # noqa: F401
    pg_sessionmaker,
    seed_teacher_paper,
    seed_upload,
    seed_user,
)
from tests.sandbox_fixtures import in_process_sandbox, sandboxed  # noqa: F401
from tests.storage_fakes import FakeStorageBackend

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

_FIXED_415 = {"detail": "The stored scan is not a readable image or PDF"}
_BIG = 10**6
#: Points per pixel at the PDF's 150 dpi.
_PT = 72 / 150


def _png(size: tuple[int, int] = (40, 60)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, "white").save(buf, format="PNG")
    return buf.getvalue()


def _two_frame_tiff() -> bytes:
    first = Image.new("RGB", (40, 60), "white")
    second = Image.new("RGB", (40, 60), "black")
    buf = io.BytesIO()
    first.save(buf, format="TIFF", save_all=True, append_images=[second])
    return buf.getvalue()


def _phone_jpeg() -> bytes:
    """An intended 48x32 landscape photo, stored as a 32x48 frame plus orientation 6."""
    exif = Image.Exif()
    exif[0x0112] = 6
    buf = io.BytesIO()
    Image.new("RGB", (32, 48), "white").save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


def _page_sizes(pdf: bytes) -> list[tuple[float, float]]:
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        return [(round(page.rect.width, 2), round(page.rect.height, 2)) for page in doc]


def _refusal(data: bytes, max_bytes: int = _BIG) -> str:
    with pytest.raises(ScanRejectedError) as caught:
        image_scan_as_pdf(data, max_bytes)
    return caught.value.reason


# -- the dispatch -------------------------------------------------------------------


def test_pdf_passes_through() -> None:
    assert scan_bytes_as_pdf(b"%PDF-1.7 body", "application/pdf", 1) == b"%PDF-1.7 body"


def test_pdf_magic_passes_through_whatever_the_stored_type() -> None:
    assert scan_bytes_as_pdf(b"%PDF-1.7 body", None, 1) == b"%PDF-1.7 body"


def test_accepted_pdf_type_passes_through_byte_for_byte() -> None:
    """A stored object accepted as a PDF is never re-read as an image."""
    assert scan_bytes_as_pdf(b"\n%PDF-1.7 body", "application/pdf", 1) == b"\n%PDF-1.7 body"


def test_image_converts_in_the_interactive_worker(
    sandboxed: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A real memory-limited child does the conversion, with the byte bound passed in."""
    calls: list[tuple[object, ...]] = []
    real_call = sandbox.INTERACTIVE_WORKER.call

    def spy(target: str, *args: object, **kwargs: object) -> object:
        calls.append((target, *args[1:]))
        return real_call(target, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(sandbox.INTERACTIVE_WORKER, "call", spy)
    out = scan_bytes_as_pdf(_png(), "image/png", _BIG)
    assert calls == [(SCAN_PDF_TARGET, _BIG)]
    assert _page_sizes(out) == [(round(40 * _PT, 2), round(60 * _PT, 2))]


# -- the conversion -----------------------------------------------------------------


def test_image_becomes_one_page() -> None:
    out = image_scan_as_pdf(_png(), _BIG)
    assert out.startswith(b"%PDF")
    assert _page_sizes(out) == [(19.2, 28.8)]


def test_every_frame_becomes_a_page() -> None:
    assert len(_page_sizes(image_scan_as_pdf(_two_frame_tiff(), _BIG))) == 2


def test_phone_orientation_is_applied() -> None:
    """Review I3: the landscape photo is a landscape page, as extraction reads it."""
    assert _page_sizes(image_scan_as_pdf(_phone_jpeg(), _BIG)) == [(23.04, 15.36)]


def test_unreadable_bytes_are_a_refusal() -> None:
    assert _refusal(b"nope") == "uncheckable"


def test_truncated_tiff_is_a_refusal() -> None:
    """Measured: Pillow raises ``TypeError`` reading this truncation, not ``OSError``."""
    assert _refusal(_two_frame_tiff()[:252]) == "uncheckable"


def test_eof_while_decoding_is_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    def truncated(self: PngImagePlugin.PngImageFile) -> None:
        raise EOFError("truncated")

    monkeypatch.setattr(PngImagePlugin.PngImageFile, "load", truncated)
    assert _refusal(_png()) == "uncheckable"


def test_format_outside_the_allowlist_is_refused_unopened() -> None:
    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, format="GIF")
    assert _refusal(buf.getvalue()) == "format_not_allowed"


def test_decompression_bomb_is_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pillow's bomb error is not an OSError: it must still end as a refusal."""
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10)
    assert _refusal(_png()) == "image_px"


def test_frame_count_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan_render, "MAX_SCAN_PAGES", 2)
    assert len(_page_sizes(image_scan_as_pdf(_two_frame_tiff(), _BIG))) == 2
    monkeypatch.setattr(scan_render, "MAX_SCAN_PAGES", 1)
    assert _refusal(_two_frame_tiff()) == "page_cap"


def _no_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    """From here on, decoding a TIFF frame fails the test: refusals come first."""

    def decoded(self: TiffImagePlugin.TiffImageFile) -> None:
        raise AssertionError("a frame was decoded")

    monkeypatch.setattr(TiffImagePlugin.TiffImageFile, "load", decoded)


def test_frame_decode_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_scan_common, "MAX_DECODE_PX", 40 * 60)
    assert len(_page_sizes(image_scan_as_pdf(_two_frame_tiff(), _BIG))) == 2
    monkeypatch.setattr(_scan_common, "MAX_DECODE_PX", 40 * 60 - 1)
    _no_decoding(monkeypatch)
    assert _refusal(_two_frame_tiff()) == "image_px"


def test_frames_pixels_together_bound(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_scan_common, "MAX_SCAN_TOTAL_PX", 2 * 40 * 60)
    assert len(_page_sizes(image_scan_as_pdf(_two_frame_tiff(), _BIG))) == 2
    monkeypatch.setattr(_scan_common, "MAX_SCAN_TOTAL_PX", 2 * 40 * 60 - 1)
    assert _refusal(_two_frame_tiff()) == "scan_px"


def test_frames_pixels_are_charged_before_decoding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_scan_common, "MAX_SCAN_TOTAL_PX", 40 * 60 - 1)
    _no_decoding(monkeypatch)
    assert _refusal(_two_frame_tiff()) == "scan_px"


def test_frame_is_reduced_to_the_page_target() -> None:
    """The real cap, not a lowered one: a patch of ``_scan_common.MAX_PAGE_PX``
    would miss ``scan_limits``'s own read of it (``MAX_AVATAR_PX``), which the
    sweep in ``test_scan_limits`` refuses. A frame of exactly the target is
    kept as is; one pixel wider is halved (``ceil(width / 2)`` x ``height / 2``)."""
    side = math.isqrt(MAX_PAGE_PX)
    assert side * side == MAX_PAGE_PX
    assert _page_sizes(image_scan_as_pdf(_png((side, side)), _BIG)) == [
        (round(side * _PT, 2), round(side * _PT, 2))
    ]
    assert _page_sizes(image_scan_as_pdf(_png((side + 1, side)), _BIG)) == [
        (round(((side + 2) // 2) * _PT, 2), round((side // 2) * _PT, 2))
    ]


def test_output_bound() -> None:
    size = len(image_scan_as_pdf(_two_frame_tiff(), _BIG))
    assert len(image_scan_as_pdf(_two_frame_tiff(), size)) == size
    assert _refusal(_two_frame_tiff(), size - 1) == "scan_content"


def test_filename() -> None:
    meta = ExamMetadata(
        subject_code="0580", paper_number=4, paper_variant=2, session_month="May/June"
    )
    assert pdf_filename(meta) == "0580-42-scan.pdf"
    assert pdf_filename(None) == "scan.pdf"


def test_filename_falls_back_for_a_non_ascii_subject_code() -> None:
    """Review I2: the validator accepts any decimal digit; the Latin-1 header cannot."""
    meta = ExamMetadata(
        subject_code="٠٥٨٠",
        paper_number=4,
        paper_variant=2,
        session_month="May/June",
    )
    assert pdf_filename(meta) == "scan.pdf"


# -- the route ----------------------------------------------------------------------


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


def _own_png(sm: sessionmaker[Session], storage: FakeStorageBackend) -> tuple[uuid.UUID, uuid.UUID]:
    student = seed_user(sm)
    pid = seed_upload(sm, student, content_type="image/png", filename="page.png")
    _store(sm, storage, pid, _png())
    return student, pid


def test_route_downloads_own_scan_only(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    sandboxed: None,  # noqa: F811
) -> None:
    sm, storage = pg_sessionmaker, FakeStorageBackend()
    student, pid = _own_png(sm, storage)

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
    student, pid = _own_png(sm, storage)
    StudentUploadRepository(sm).set_metadata(
        pid,
        ExamMetadata(
            subject_code="0580", paper_number=4, paper_variant=2, session_month="May/June"
        ),
    )

    resp = _client(sm, storage, student, Role.student).get(f"/api/marking/{pid}/pdf")
    assert resp.headers["content-disposition"] == 'attachment; filename="0580-42-scan.pdf"'


def test_route_non_ascii_subject_code_is_served_as_scan_pdf(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """Review I2: the stored metadata is accepted as is; only the header name falls back."""
    sm, storage = pg_sessionmaker, FakeStorageBackend()
    student, pid = _own_png(sm, storage)
    StudentUploadRepository(sm).set_metadata(
        pid,
        ExamMetadata(
            subject_code="٠٥٨٠",
            paper_number=4,
            paper_variant=2,
            session_month="May/June",
        ),
    )

    resp = _client(sm, storage, student, Role.student).get(f"/api/marking/{pid}/pdf")
    assert resp.status_code == 200
    assert resp.headers["content-disposition"] == 'attachment; filename="scan.pdf"'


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
    assert resp.json() == _FIXED_415


def test_route_decompression_bomb_is_the_fixed_415(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    in_process_sandbox: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In process, so the patched bomb threshold is the one the conversion sees."""
    sm, storage = pg_sessionmaker, FakeStorageBackend()
    student, pid = _own_png(sm, storage)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10)

    resp = _client(sm, storage, student, Role.student).get(f"/api/marking/{pid}/pdf")
    assert resp.status_code == 415
    assert resp.json() == _FIXED_415


def test_route_stored_object_bound(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The storage read is capped: at the bound it is served, past it the fixed 415."""
    sm, storage = pg_sessionmaker, FakeStorageBackend()
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store(sm, storage, pid, b"%PDF-1.7 stored")
    client = _client(sm, storage, student, Role.student)

    monkeypatch.setattr(marking, "_PDF_MAX_BYTES", len(b"%PDF-1.7 stored"))
    assert client.get(f"/api/marking/{pid}/pdf").content == b"%PDF-1.7 stored"
    monkeypatch.setattr(marking, "_PDF_MAX_BYTES", len(b"%PDF-1.7 stored") - 1)
    resp = client.get(f"/api/marking/{pid}/pdf")
    assert resp.status_code == 415
    assert resp.json() == _FIXED_415


def test_route_converted_pdf_bound(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A converted image over the response bound is the fixed 415, not a large body."""
    sm, storage = pg_sessionmaker, FakeStorageBackend()
    student, pid = _own_png(sm, storage)
    monkeypatch.setattr(marking, "_PDF_MAX_BYTES", len(_png()) + 1)

    resp = _client(sm, storage, student, Role.student).get(f"/api/marking/{pid}/pdf")
    assert resp.status_code == 415
    assert resp.json() == _FIXED_415


def test_route_missing_object_is_the_unknown_paper_404(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """The owner's missing object and a stranger's unknown paper are the same body."""
    sm, storage = pg_sessionmaker, FakeStorageBackend()
    student = seed_user(sm)
    pid = seed_upload(sm, student, content_type="image/png", filename="page.png")

    missing = _client(sm, storage, student, Role.student).get(f"/api/marking/{pid}/pdf")
    unknown = _client(sm, storage, seed_user(sm), Role.student).get(f"/api/marking/{pid}/pdf")
    assert missing.status_code == unknown.status_code == 404
    assert missing.content == unknown.content
    assert "uploads/" not in missing.text
