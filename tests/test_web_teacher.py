"""Tests for the Teacher portal FastAPI endpoints (``lemely.web.routers.teacher``).

No live Gemini: the client is mocked where a route would call it, and the
:class:`HistoryStore` is seeded in a tmp directory. Papers live in
``teacher_papers`` (:class:`~lemely.db.teacher_paper_repo.TeacherPaperRepository`)
and their scans in a :class:`~tests.storage_fakes.FakeStorageBackend` — a
graded paper is seeded by writing both directly (:func:`_seed_graded_paper`),
so no extraction/marking network calls occur. Every assertion checks a
*data-backed* field; structurally-empty fields (retention, national
benchmarks) are asserted empty/None.
"""

from __future__ import annotations

import contextlib
import json
import re
import sys
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
import structlog.testing
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.core.history import PaperRecord, StudentHistory, now_iso
from lemely.core.loose_schemas import MarkScheme
from lemely.core.schemas import (
    AccuracyReport,
    ConfidenceBand,
    CorrectedQuestion,
    CorrectionResult,
    ExamMetadata,
    ExtractedAnswers,
    GradePrediction,
    WeakArea,
    WeaknessReport,
)
from lemely.db.at_risk_repo import AtRiskAckService
from lemely.db.base import Base
from lemely.db.class_repo import ClassService
from lemely.db.exam_cells_repo import ExamCellsRepository
from lemely.db.models import Attempt, ClassEnrollment, ReviewQueueItem, TeacherPaper, User
from lemely.db.models.enums import (
    AttemptOrigin,
    DifficultySource,
    QuestionDifficulty,
    QuestionSource,
    ReviewStatus,
    Role,
    UploadStatus,
)
from lemely.db.models.quizzes import QuestionBank
from lemely.db.question_bank_repo import QuestionBankService
from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
from lemely.db.teacher_paper_repo import TeacherPaperRepository, TeacherPaperRow
from lemely.io import scheme_parse
from lemely.io.gemini import GeminiClient
from lemely.io.history_store import HistoryStore
from lemely.io.scan_metadata import CoverRead
from lemely.runtime import sandbox
from lemely.runtime.config import DatabaseSettings, SandboxSettings, Settings, load_settings
from lemely.runtime.errors import ExternalServiceError
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_at_risk_ack_service,
    get_auth_context,
    get_boundary_store,
    get_class_service,
    get_exam_cells_repo,
    get_gemini_client,
    get_history_store,
    get_question_bank_service,
    get_scheme_corpus_repo,
    get_settings,
    get_storage_backend,
    get_teacher_paper_repo,
)
from lemely.web.routers import teacher
from tests.fakes_scheme_pdfs import synthetic_theory_scheme_pdf, whitespace_bomb_pdf
from tests.fakes_worker_bombs import peak_rss_bytes, reset_peak_rss
from tests.sandbox_fixtures import in_process_sandbox, sandboxed  # noqa: F401
from tests.storage_fakes import FakeStorageBackend

if TYPE_CHECKING:
    from collections.abc import Iterator

    from httpx import Response

# A real, deterministically-parseable CAIE mark scheme PDF (0625 Physics),
# already used across the suite as the canonical "real, parseable scheme"
# fixture (see e.g. tests/test_cli.py's REAL_MARK_SCHEME, the pre-parsed JSON
# sibling of this same PDF).
_REAL_SCHEME_PDF = Path("Sources/Physics/MarkingSchemes/0625_m20_ms_12.pdf")


class _StopForTest(Exception):
    """Raised by a ``correct_paper`` spy to short-circuit ``grade_paper``.

    Lets the ``equivalence_gate`` forwarding tests below assert on the
    kwargs ``grade_paper`` passed along, without needing a Gemini client or
    letting the (unmocked) rest of the pipeline run.
    """


# ---------------------------------------------------------------------------
# Fixtures.
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _scheme_cover_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """Scheme resolution is replaced wholesale in this module, junk scheme bytes included.

    The teacher job reads an attached scheme's cover for its paper before it resolves the
    scheme when the scan names no exam (owner decision 98). Here the "scheme" is the bytes
    ``%PDF-1.4 scheme`` and ``resolve_mark_scheme`` is a stub that never opens it, so nothing
    could be read. The cover read, and the refusals it makes, are tested against real covers
    in ``tests/test_inactive_subject_teacher.py`` and ``tests/test_scheme_identity.py``.
    """
    from lemely.web.routers import student as student_router

    monkeypatch.setattr(student_router, "require_scheme_paper_markable", lambda *_a, **_k: None)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """A Settings instance whose output_dir points at an isolated tmp directory.

    ``gemini_api_key`` is forced to ``None`` rather than left to whatever
    ``load_settings()`` happened to read from ``os.environ``: most of this
    module's tests (via the ``client`` fixture) rely on "no key configured"
    to keep metadata detection off, and a developer's own exported
    ``GEMINI_API_KEY`` (CLAUDE.md has them export one) — or another test
    leaking it into the process env — must not silently flip that branch on.
    Tests that need a key ask for one explicitly via :func:`_key_settings`.

    Built with :meth:`~pydantic.BaseModel.model_copy`, not
    ``model_dump()``/``model_validate()``: ``Settings`` is a
    ``pydantic-settings`` ``BaseSettings`` whose ``env_settings`` source
    outranks explicit init data (see ``settings_customise_sources`` in
    ``lemely/runtime/config.py`` — env beats init by design), so
    round-tripping through ``model_validate`` re-reads ``GEMINI_API_KEY``
    from the environment and silently discards an explicit
    ``gemini_api_key=None`` override. ``model_copy`` just copies fields; it
    does not revalidate against the environment.
    """
    base = load_settings()
    return base.model_copy(
        update={
            "paths": base.paths.model_copy(update={"output_dir": tmp_path / "outputs"}),
            "gemini_api_key": None,
            # Every default task tag is claude- since sub-project C: its key gates detection.
            "anthropic_api_key": None,
        }
    )


@pytest.fixture
def history_store(settings: Settings) -> HistoryStore:
    """A HistoryStore rooted under the tmp output_dir."""
    return HistoryStore(settings.paths.output_dir / "history")


@pytest.fixture
def gemini_client() -> MagicMock:
    """A mocked GeminiClient — never makes network calls."""
    return MagicMock(spec=GeminiClient)


@pytest.fixture
def teacher_user(pg_sessionmaker: sessionmaker[Session]) -> uuid.UUID:
    """A real ``teacher`` :class:`User` row — ``TeacherPaper.uploaded_by`` is a FK to it.

    ``pg_sessionmaker`` is defined later in this module (see the
    Postgres-backed fixtures section below); pytest resolves fixtures by
    name across the whole module regardless of definition order, so this
    forward reference is fine.
    """
    uid = uuid.uuid4()
    with pg_sessionmaker.begin() as session:
        session.add(User(id=uid, email=f"{uid.hex}@example.com", role=Role.teacher))
    return uid


@pytest.fixture
def paper_repo(pg_sessionmaker: sessionmaker[Session]) -> TeacherPaperRepository:
    """A :class:`TeacherPaperRepository` bound to the same throwaway database."""
    return TeacherPaperRepository(pg_sessionmaker, stale_after=timedelta(seconds=900))


@pytest.fixture
def corpus_repo(pg_sessionmaker: sessionmaker[Session]) -> SchemeCorpusRepository:
    """A :class:`SchemeCorpusRepository` bound to the same throwaway database (spec §4.3)."""
    return SchemeCorpusRepository(pg_sessionmaker)


@pytest.fixture
def storage_backend() -> FakeStorageBackend:
    """An in-memory :class:`StorageBackend` double — no network, no local disk."""
    return FakeStorageBackend()


@pytest.fixture
def scheme_pdf_bytes() -> bytes:
    """Bytes of a real, deterministically-parseable CAIE mark scheme (0625, Physics).

    ``0625`` is a bundled syllabus (see ``lemely.io.syllabus_topics``), so a
    scheme parsed from this file always has somewhere to file under —
    ``SchemeCorpusRepository.store`` never returns ``None`` for it.
    """
    return _REAL_SCHEME_PDF.read_bytes()


@pytest.fixture
def client(
    settings: Settings,
    history_store: HistoryStore,
    gemini_client: MagicMock,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    corpus_repo: SchemeCorpusRepository,
    teacher_user: uuid.UUID,
) -> Iterator[TestClient]:
    """A TestClient with the shared singletons — repo and storage included — overridden."""
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_history_store] = lambda: history_store
    app.dependency_overrides[get_gemini_client] = lambda: gemini_client
    app.dependency_overrides[get_teacher_paper_repo] = lambda: paper_repo
    app.dependency_overrides[get_storage_backend] = lambda: storage_backend
    app.dependency_overrides[get_scheme_corpus_repo] = lambda: corpus_repo
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(teacher_user), role="teacher"
    )
    yield TestClient(app)
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Postgres-backed fixtures for routes needing the real class model (P3.3:
# overview scoping, student detail, at-risk list) and, since this task, every
# paper route too (papers now live in Postgres). Self-contained (mirrors
# ``tests/test_web_classes.py``/``tests/test_class_repo.py``) rather than
# shared via conftest.
# ---------------------------------------------------------------------------


def _server_reachable(url: str) -> bool:
    server_url = make_url(url).set(database="postgres")
    engine = create_engine(server_url)
    try:
        with engine.connect():
            return True
    except OperationalError:
        return False
    finally:
        engine.dispose()


@pytest.fixture
def pg_sessionmaker() -> Iterator[sessionmaker[Session]]:
    """A sessionmaker bound to a throwaway Postgres DB; skips if unreachable."""
    base_url = DatabaseSettings().url
    if not _server_reachable(base_url):
        pytest.skip("local Postgres not reachable")

    server_url = make_url(base_url).set(database="postgres")
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    dbname = f"lemely_test_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))

    engine = create_engine(make_url(base_url).set(database=dbname))
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture
def class_service(pg_sessionmaker: sessionmaker[Session]) -> ClassService:
    return ClassService(pg_sessionmaker)


@pytest.fixture
def bank_service(pg_sessionmaker: sessionmaker[Session]) -> QuestionBankService:
    return QuestionBankService(pg_sessionmaker)


@pytest.fixture
def ack_service(
    pg_sessionmaker: sessionmaker[Session], class_service: ClassService
) -> AtRiskAckService:
    return AtRiskAckService(pg_sessionmaker, class_service)


def _seed_user(sm: sessionmaker[Session], role: Role, display_name: str | None = None) -> uuid.UUID:
    uid = uuid.uuid4()
    with sm.begin() as session:
        session.add(User(id=uid, email=f"{uid}@example.com", role=role, display_name=display_name))
    return uid


def _seed_bank_row(
    sm: sessionmaker[Session],
    *,
    subject_code: str,
    difficulty: QuestionDifficulty = QuestionDifficulty.standard,
    owner_id: uuid.UUID | None = None,
    source: QuestionSource = QuestionSource.generated,
    difficulty_source: DifficultySource = DifficultySource.declared_by_generator,
    prompt: str = "A dummy prompt",
    source_question_ids: list[str] | None = None,
) -> uuid.UUID:
    from lemely.db.models.enums import ExamBoard

    row_id = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            QuestionBank(
                id=row_id,
                board=ExamBoard.caie,
                subject_code=subject_code,
                source=source,
                owner_id=owner_id,
                difficulty=difficulty,
                difficulty_source=difficulty_source,
                question_type="explanation",
                prompt=prompt,
                total_marks=2,
                source_question_ids=source_question_ids or [],
            )
        )
    return row_id


def _use_bank_service(client: TestClient, bank_service: QuestionBankService) -> None:
    """Override ``get_question_bank_service`` on ``client`` for a real-tenancy test."""
    client.app.dependency_overrides[get_question_bank_service] = lambda: bank_service  # type: ignore[union-attr]


class _NoBoundaries:
    def resolve(self, metadata):
        return {}, "global_default"


def _use_class_service(client: TestClient, class_service: ClassService) -> None:
    """Override ``get_class_service`` on ``client`` for a real-tenancy test.

    Also wires ``get_at_risk_ack_service`` to an :class:`AtRiskAckService`
    bound to the *same* throwaway Postgres database/``ClassService`` (P3.4b) —
    every at-risk-serving route (overview, student detail, at-risk list) now
    depends on it too, since D3.5 requires each to populate the acknowledged
    state. Reaching into ``class_service``'s private sessionmaker keeps every
    existing call site of this helper working unchanged rather than needing a
    second override call threaded through 15+ pre-existing tests.
    """
    client.app.dependency_overrides[get_class_service] = lambda: class_service  # type: ignore[union-attr]
    client.app.dependency_overrides[get_at_risk_ack_service] = lambda: AtRiskAckService(
        class_service._sessionmaker,
        class_service,
    )
    client.app.dependency_overrides[get_boundary_store] = lambda: _NoBoundaries()  # type: ignore[union-attr]
    client.app.dependency_overrides[get_exam_cells_repo] = lambda: ExamCellsRepository(  # type: ignore[union-attr]
        class_service._sessionmaker
    )


def _auth_as(client: TestClient, user_id: uuid.UUID, role: Role) -> None:
    """Override ``get_auth_context`` on ``client`` to authenticate as ``user_id``."""
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(user_id), role=role.value
    )


# ---------------------------------------------------------------------------
# Builders (real core objects — nothing fabricated).
# ---------------------------------------------------------------------------


def _scheme() -> MarkScheme:
    """A minimal, real :class:`MarkScheme` for tests that stand in a resolved scheme.

    ``TeacherPaperRepository.set_mark_scheme`` persists whatever
    ``resolve_mark_scheme`` returns via ``.model_dump(mode="json")``
    (spec §4.2 — regrades reuse the cached scheme), so a bare ``object()``
    double — fine when the old in-process store just held the reference — no
    longer stands in for "some mark scheme, contents unimportant": it must
    round-trip through Pydantic.
    """
    from lemely.core.loose_schemas import (
        AnswerPoint,
        MarkSchemeMetadata,
        PaperType,
        Question,
        QuestionType,
        SchemeFormat,
        SessionMonth,
    )

    return MarkScheme(
        metadata=MarkSchemeMetadata(
            subject="Physics",
            subject_code="0625",
            paper_number=3,
            paper_variant=1,
            session_month=SessionMonth.MAY_JUNE,
            session_year=2020,
            paper_type=PaperType.THEORY_CORE,
            maximum_mark=2,
            scheme_format=SchemeFormat.POINT_BASED,
        ),
        questions=[
            Question(
                id="5b",
                marks=2,
                type=QuestionType.RECALL,
                answer_points=[AnswerPoint(id="p1", point="correct", marks=2)],
            )
        ],
    )


def _metadata(subject_code: str = "0625", paper_number: int = 3) -> ExamMetadata:
    return ExamMetadata(
        subject_code=subject_code,
        paper_number=paper_number,
        paper_variant=1,
        session_month="May/June",
        session_year=2020,
    )


def _report(
    *,
    awarded: int = 2,
    maximum: int = 4,
    confidence_score: float = 0.6,
    needs_review: bool = True,
    topic: str = "Moments",
    grade: str = "D",
    question_ids: tuple[str, ...] = ("5b",),
    plagiarism_flagged: bool = False,
) -> AccuracyReport:
    """Build a real AccuracyReport with one non-MCQ question per id in ``question_ids``.

    ``awarded``/``maximum`` are per question; the report-level totals are scaled
    by the question count so a multi-question report stays internally consistent
    (a paper whose parts sum to more than its own total would be fabricated
    data, and the grading console reads both). The single-question default is
    unchanged — every scaling factor is 1 — so existing callers see the same
    object they always did.
    """
    questions = [
        CorrectedQuestion(
            question_id=question_id,
            awarded_marks=awarded,
            maximum_marks=maximum,
            confidence=ConfidenceBand.LOW if needs_review else ConfidenceBand.HIGH,
            confidence_score=confidence_score,
            needs_teacher_review=needs_review,
            marker_source="ai",
            topic=topic,
            plagiarism_flagged=plagiarism_flagged,
        )
        for question_id in question_ids
    ]
    count = len(question_ids)
    correction = CorrectionResult(metadata=_metadata(), questions=questions)
    weaknesses = WeaknessReport(
        weak_areas=[
            WeakArea(
                topic=topic,
                lost_marks=(maximum - awarded) * count,
                maximum_marks=maximum * count,
                accuracy=awarded / maximum,
                question_ids=list(question_ids),
            )
        ],
        needs_teacher_review=needs_review,
    )
    prediction = GradePrediction(
        awarded_marks=awarded * count,
        maximum_marks=maximum * count,
        percentage=round(awarded / maximum * 100, 2),
        grade=grade,
        confidence=ConfidenceBand.LOW,
        needs_teacher_review=needs_review,
    )
    return AccuracyReport(correction=correction, weaknesses=weaknesses, grade_prediction=prediction)


def _seed_graded_paper(
    repo: TeacherPaperRepository,
    storage: FakeStorageBackend,
    owner: uuid.UUID,
    report: AccuracyReport,
) -> str:
    """Write a ``complete`` row plus its scan directly — the graded-paper fixture.

    Replaces the old ``papers_store.put(_PaperEntry(..., report=report))``
    idiom: there is no in-process entry to attach a pre-built report to any
    more, so a "graded paper" is a row this helper writes straight through
    the repository and storage seam, exactly as a finished
    :func:`~lemely.web.routers.teacher._run_grading_job` run would have left
    it. No extraction/marking call happens — this is the report-seeding path,
    not the grading path.
    """
    pid = uuid.uuid4()
    key = f"teacher/{owner}/{pid.hex}/scan.pdf"
    # Read the bucket, never hardcode it. The default moved from "uploads" to
    # "lemely-uploads" when GCS's global namespace made a bare name unusable,
    # and a literal here seeds the scan where the grading job does not look —
    # which surfaces as "the regrade job never started", not as a storage
    # error, because `_run_grading_job` swallows the miss into a failed run.
    # The `settings` fixture overrides only `paths`, so this matches what the
    # app under test reads.
    storage.upload(load_settings().storage.bucket, key, b"%PDF-1.4 seeded", "application/pdf")
    repo.create(
        paper_id=pid,
        uploaded_by=owner,
        storage_path=key,
        scheme_storage_path=None,
        original_filename="scan.pdf",
        content_type="application/pdf",
        byte_size=15,
    )
    repo.claim_run(pid)
    repo.finish(pid, report, run_token=repo.run_token(pid))
    return str(pid)


def _seed_history_record(
    store: HistoryStore,
    student_id: str,
    *,
    percentage: float,
    grade: str,
    topic: str = "Thermal physics",
    recorded_at: str | None = None,
    origin: str = "past_paper",
) -> None:
    """Append one PaperRecord. ``recorded_at`` defaults to *now* (not stale).

    A fixed past date used to be the default here, but the D3.3 at-risk engine
    treats >=14-days-since-last-paper as its own inactivity rule — a hardcoded
    old date would silently make every seeded student inactive under real
    wall-clock time. Callers testing that rule pass ``recorded_at`` explicitly.

    ``origin`` (added P3.7 chunk a) lets a caller seed a ``quiz`` record —
    the marking path always writes ``grade=""`` for one (D3.9), so a caller
    testing the quiz-has-no-grade case should also pass ``grade=""``.
    """
    store.append(
        student_id,
        PaperRecord(
            student_id=student_id,
            metadata=_metadata(),
            awarded_marks=int(percentage / 100 * 80),
            maximum_marks=80,
            percentage=percentage,
            grade=grade,
            weak_areas=[
                WeakArea(
                    topic=topic,
                    lost_marks=10,
                    maximum_marks=40,
                    accuracy=0.75,
                    question_ids=["3a"],
                )
            ],
            recorded_at=recorded_at if recorded_at is not None else now_iso(),
            origin=origin,  # type: ignore[arg-type]
        ),
    )


# ---------------------------------------------------------------------------
# Uploads (path traversal / size cap / detection failure).
# ---------------------------------------------------------------------------


def _key_settings(settings: Settings) -> Settings:
    """Return a copy of ``settings`` carrying a dummy API key.

    Uses :meth:`~pydantic.BaseModel.model_copy` for the same reason the
    ``settings`` fixture above does: ``model_dump()``/``model_validate()``
    round-trips a ``BaseSettings`` back through ``env_settings``, which
    outranks the explicit data, so a developer's exported ``GEMINI_API_KEY``
    silently replaced this dummy and the tests ran against a real credential
    locally while CI ran them against ``"test-key"``. ``model_copy`` sets the
    field and nothing else.
    """
    from pydantic import SecretStr

    return settings.model_copy(
        update={"gemini_api_key": SecretStr("test-key"), "anthropic_api_key": SecretStr("test-key")}
    )


def test_upload_filename_cannot_escape_sandbox(
    client: TestClient, storage_backend: FakeStorageBackend, teacher_user: uuid.UUID
) -> None:
    """A traversal filename is sanitised to a basename inside the object key.

    There is no filesystem sandbox to escape any more (D6.13's successor):
    the scan lives at a server-generated key in object storage, and the
    traversal segments in the client's filename must not survive into it.
    """
    resp = client.post(
        "/api/papers/upload",
        files={"scan": ("../../../../etc/evil.pdf", b"%PDF-1.4 data", "application/pdf")},
    )
    assert resp.status_code == 200
    paper_id = resp.json()["paperId"]

    keys = [k for (_bucket, k) in storage_backend._objects]
    assert keys == [f"teacher/{teacher_user}/{uuid.UUID(paper_id).hex}/evil.pdf"]


def test_upload_saves_the_page_crops(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    """The ``crops`` field is stored on the row, as the browser's JSON round-trips it."""
    crops = [
        {"page": 1, "corners": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]], "rotation": 90}
    ]
    resp = client.post(
        "/api/papers/upload",
        files={"scan": ("scan.pdf", b"%PDF-1.4 data", "application/pdf")},
        data={"crops": json.dumps(crops)},
    )
    assert resp.status_code == 200, resp.text
    with pg_sessionmaker() as session:
        row = session.get(TeacherPaper, uuid.UUID(resp.json()["paperId"]))
        assert row is not None and row.page_crops == crops


def test_upload_refuses_bad_crops_before_storing_anything(
    client: TestClient, storage_backend: FakeStorageBackend
) -> None:
    resp = client.post(
        "/api/papers/upload",
        files={"scan": ("scan.pdf", b"%PDF-1.4 data", "application/pdf")},
        data={"crops": "{not json"},
    )
    assert resp.status_code == 422
    assert storage_backend._objects == {}


def test_upload_over_size_cap_is_413(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A scan larger than the module cap is rejected with 413, not written whole."""
    monkeypatch.setattr(teacher, "_MAX_UPLOAD_BYTES", 8)
    resp = client.post(
        "/api/papers/upload",
        files={"scan": ("scan.pdf", b"way too many bytes here", "application/pdf")},
    )
    assert resp.status_code == 413


def test_upload_rejects_an_oversized_page_geometry_with_422(
    client: TestClient, storage_backend: FakeStorageBackend
) -> None:
    """Spec 2026-09-26 §6: a PDF that declares a 14400 pt page is refused at
    upload with a clear 422, before it is stored; 413 stays for byte size."""
    import io

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument.new()
    pdf.new_page(14400, 14400)
    buf = io.BytesIO()
    pdf.save(buf)
    pdf.close()
    resp = client.post(
        "/api/papers/upload",
        files={"scan": ("scan.pdf", buf.getvalue(), "application/pdf")},
    )
    assert resp.status_code == 422
    assert "too large to process" in resp.json()["detail"]
    assert storage_backend._objects == {}, "a rejected scan must never reach storage"


def test_upload_rejects_a_scan_over_the_total_pixel_cap_with_422(
    client: TestClient, storage_backend: FakeStorageBackend
) -> None:
    """Final review I1: 40 pages that each pass the per-page cap but together
    cannot fit 160 Mpx at the 100 DPI floor are refused at upload."""
    import io

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument.new()
    for _ in range(40):
        pdf.new_page(1700, 1700)
    buf = io.BytesIO()
    pdf.save(buf)
    pdf.close()
    resp = client.post(
        "/api/papers/upload",
        files={"scan": ("scan.pdf", buf.getvalue(), "application/pdf")},
    )
    assert resp.status_code == 422
    assert "160 megapixels" in resp.json()["detail"]
    assert storage_backend._objects == {}, "a rejected scan must never reach storage"


def test_upload_rejects_a_content_stream_bomb_with_422(client: TestClient) -> None:
    """Task 11b: normal A4 geometry, 218 KB on the wire, 112 MB of path
    operators once inflated -- refused at upload from the raw stream."""
    from tests.pdf_fakes import page_bomb_pdf

    resp = client.post(
        "/api/papers/upload",
        files={"scan": ("scan.pdf", page_bomb_pdf(112_000_000), "application/pdf")},
    )
    assert resp.status_code == 422
    assert "drawing" in resp.json()["detail"]


def test_an_upload_refused_for_its_content_is_logged_without_its_bytes(
    client: TestClient,
) -> None:
    """Final review, Important 3: an upload the scan check refuses left no
    trace in the logs, so an operator could not see why teachers' uploads
    were failing. One structured line: the refusal class, the file's size
    and its declared content type -- never the file itself."""
    import structlog.testing

    from tests.pdf_fakes import page_bomb_pdf

    bomb = page_bomb_pdf(112_000_000)
    with structlog.testing.capture_logs() as logs:
        resp = client.post(
            "/api/papers/upload",
            files={"scan": ("scan.pdf", bomb, "application/pdf")},
        )
    assert resp.status_code == 422
    refused = [entry for entry in logs if entry["event"] == "upload_refused"]
    assert refused == [
        {
            "event": "upload_refused",
            "log_level": "warning",
            "refusal": "ScanTooLargeError",
            "reason": "page_content",
            "byte_size": len(bomb),
            "content_type": "application/pdf",
        }
    ]


def test_an_upload_over_the_byte_cap_is_logged_without_its_bytes() -> None:
    """Final review, Important 3: the 413 for an upload over the byte cap
    is logged the same way, with ``too_large`` as its refusal class."""
    import structlog.testing
    from fastapi import HTTPException

    from lemely.web.upload_utils import check_upload_cap

    with structlog.testing.capture_logs() as logs, pytest.raises(HTTPException) as caught:
        check_upload_cap(b"x" * 9, max_bytes=8, content_type="image/png")
    assert caught.value.status_code == 413
    assert logs == [
        {
            "event": "upload_refused",
            "log_level": "warning",
            "refusal": "too_large",
            "byte_size": 9,
            "content_type": "image/png",
        }
    ]


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_refuses_a_stored_content_stream_bomb(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """A stored upload that pre-dates the upload check is refused at render,
    not rendered into an OOM. Seeded directly into storage: the upload route
    now rejects the bomb, which is the point.

    Fix round 2, minor 3: this route does not mock its renderer, so a
    regression in `check_pdf_content` would render the real 112 MB bomb here
    -- unlike the rasterise-level tests, which already patch pdfium's
    `render`. Patches pymupdf's `Page.get_pixmap` the same way and asserts it
    is never called, so a future regression fails this test cleanly instead
    of rendering the bomb for real and risking the CI runner.
    """
    from unittest.mock import patch

    import pymupdf

    from tests.pdf_fakes import page_bomb_pdf

    bomb = page_bomb_pdf(112_000_000)
    paper_id = uuid.uuid4()
    key = f"teacher/{teacher_user}/{paper_id.hex}/scan.pdf"
    storage_backend.upload(settings.storage.bucket, key, bomb, "application/pdf")
    paper_repo.create(
        paper_id=paper_id,
        uploaded_by=teacher_user,
        storage_path=key,
        scheme_storage_path=None,
        original_filename="scan.pdf",
        content_type="application/pdf",
        byte_size=len(bomb),
    )

    with patch.object(pymupdf.Page, "get_pixmap") as get_pixmap:
        preview = client.get(f"/api/papers/{paper_id}/preview")
    get_pixmap.assert_not_called()
    assert preview.status_code == 422
    assert "drawing" in preview.json()["detail"]


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_refuses_an_object_stream_bomb_before_opening_the_scan(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """Task 9c review round 2: with a broken xref, MuPDF repairs the file while
    opening it and parses every object stream it finds -- a 20 KB file took a
    bare ``pymupdf.open`` to 459 MB. The preview bounds object streams from
    the raw bytes first: 422, and MuPDF never opens the file."""
    from unittest.mock import patch

    import pymupdf

    from lemely.io.scan_limits import MAX_OBJECT_STREAM_BYTES
    from tests.pdf_fakes import shared_container_broken_xref_pdf

    scan = shared_container_broken_xref_pdf(MAX_OBJECT_STREAM_BYTES // 2 + 1_000)
    paper_id = uuid.uuid4()
    key = f"teacher/{teacher_user}/{paper_id.hex}/scan.pdf"
    storage_backend.upload(settings.storage.bucket, key, scan, "application/pdf")
    paper_repo.create(
        paper_id=paper_id,
        uploaded_by=teacher_user,
        storage_path=key,
        scheme_storage_path=None,
        original_filename="scan.pdf",
        content_type="application/pdf",
        byte_size=len(scan),
    )

    with patch.object(pymupdf, "open", side_effect=AssertionError("MuPDF opened")) as opened:
        preview = client.get(f"/api/papers/{paper_id}/preview")
    opened.assert_not_called()
    assert preview.status_code == 422, preview.text
    assert "compressed internal data" in preview.json()["detail"]


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_prescans_pdf_bytes_stored_under_an_image_content_type(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """Final review, item 4: the preview chose whether to pre-scan from the
    client-supplied content type, but MuPDF sniffs the bytes -- PDF bytes
    stored as ``image/png`` skipped the pre-scan and were repaired at open.
    The preview decides from the bytes (``looks_like_pdf``), as the crop
    route and extraction do: 422, and MuPDF never opens the file."""
    from unittest.mock import patch

    import pymupdf

    from lemely.io.scan_limits import MAX_OBJECT_STREAM_BYTES
    from tests.pdf_fakes import shared_container_broken_xref_pdf

    scan = shared_container_broken_xref_pdf(MAX_OBJECT_STREAM_BYTES // 2 + 1_000)
    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        scan,
        content_type="image/png",
        name="scan.png",
    )

    with patch.object(pymupdf, "open", side_effect=AssertionError("MuPDF opened")) as opened:
        preview = client.get(f"/api/papers/{paper_id}/preview")
    opened.assert_not_called()
    assert preview.status_code == 422, preview.text
    assert "compressed internal data" in preview.json()["detail"]


def test_preview_of_image_bytes_stored_as_a_pdf_renders_the_image(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """The other way round: a PNG stored as ``application/pdf`` is drawn as the
    image it is -- the bytes decide which opener runs, not the stored
    content type."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (100, 140), "white").save(buf, "PNG")
    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        buf.getvalue(),
        content_type="application/pdf",
        name="scan.pdf",
    )

    preview = client.get(f"/api/papers/{paper_id}/preview")

    assert preview.status_code == 200, preview.text
    assert preview.content.startswith(b"\x89PNG\r\n\x1a\n")


def _blank_pages_pdf(pages: int) -> bytes:
    """A PDF of ``pages`` blank A4 pages."""
    import pymupdf

    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page(width=595.0, height=842.0)
    scan: bytes = doc.tobytes()
    doc.close()
    return scan


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_serves_page_one_of_a_stored_scan_over_the_page_cap(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """Owner decision S3 (#269): the preview renders one page, so it takes the
    crop's page rule, not the whole-document cap. A stored scan of 41-200
    pages (stored before the upload cap, which the upload route now refuses)
    keeps its thumbnail. Seeded directly into storage for that reason."""
    from lemely.io.scan_limits import MAX_SCAN_PAGES

    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        _blank_pages_pdf(MAX_SCAN_PAGES + 1),
        content_type="application/pdf",
        name="scan.pdf",
    )

    preview = client.get(f"/api/papers/{paper_id}/preview")

    assert preview.status_code == 200, preview.text
    assert preview.headers["content-type"] == "image/png"
    assert preview.content.startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_refuses_a_stored_scan_over_max_crop_pages(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """The crop's page rule bounds the preview too: past ``MAX_CROP_PAGES`` the
    page tree costs too much to read, so the scan is refused with the crop's
    message and nothing is drawn."""
    from unittest.mock import patch

    import pymupdf

    from lemely.io.scan_limits import _CROP_PAGES_MESSAGE, MAX_CROP_PAGES

    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        _blank_pages_pdf(MAX_CROP_PAGES + 1),
        content_type="application/pdf",
        name="scan.pdf",
    )

    with patch.object(pymupdf.Page, "get_pixmap") as get_pixmap:
        preview = client.get(f"/api/papers/{paper_id}/preview")
    get_pixmap.assert_not_called()
    assert preview.status_code == 422, preview.text
    assert preview.json()["detail"] == _CROP_PAGES_MESSAGE


def test_upload_with_a_malformed_page_tree_still_succeeds(
    client: TestClient, paper_repo: TeacherPaperRepository
) -> None:
    """Regression: a PDF that opens but has a page that will not load (a
    broken ``/Kids`` entry, an inflated ``/Count``) used to crash this route
    with a 500 (``lemely.io.scan_limits.plan_pdf_pages`` raised pypdfium2's
    own ``PdfiumError``, uncaught). It must upload exactly like any other
    scan this module cannot fully make sense of -- extraction handles it
    later, same as before this task existed.

    ``_settle`` drains the background grading job before the test (and its
    DB fixtures) tear down -- without it, that job can still be rasterising
    the malformed PDF (and legitimately failing on it) when the throwaway
    Postgres connection it holds is closed underneath it.
    """
    from tests.pdf_fakes import pdf_with_missing_kid_object

    resp = client.post(
        "/api/papers/upload",
        files={"scan": ("scan.pdf", pdf_with_missing_kid_object(), "application/pdf")},
    )
    assert resp.status_code == 200
    _settle(paper_repo, resp.json()["paperId"])


def test_detection_failure_is_recorded_without_failing_the_upload(
    settings: Settings,
    history_store: HistoryStore,
    gemini_client: MagicMock,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    corpus_repo: SchemeCorpusRepository,
    teacher_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A detection crash is warned about but never rejects or loses the scan.

    Detection runs inside the background job (D6.13), so the upload response
    is long back before it has an answer either way. This asserts the two
    real consequences of a crash there: a ``WARNING`` naming it, and the scan
    itself still sitting in storage regardless — the job goes on to its
    (unrelated) terminal state rather than losing the upload or dying on the
    detection exception. Every upload is a batch of one and its exam is read
    with its cover, so the warning is the cover read's fixed sentence; the
    exam-only ``DETECTION_FAILED_MESSAGE`` is for a paper with no cover to
    read (``tests/test_teacher_cover_job.py``).
    """
    from lemely.runtime.events import EventType, bus
    from lemely.web.services.cover_link import COVER_READ_FAILED_MESSAGE

    def _boom(_client: object) -> object:
        raise RuntimeError("detection exploded")

    monkeypatch.setattr(teacher, "ScanMetadataExtractor", _boom)

    warnings: list[str] = []

    def _capture(**payload: object) -> None:
        warnings.append(str(payload.get("message")))

    bus.subscribe(EventType.WARNING, _capture)
    try:
        with _key_client(
            settings,
            history_store,
            gemini_client,
            paper_repo,
            storage_backend,
            corpus_repo,
            teacher_user,
        ) as local:
            resp = local.post(
                "/api/papers/upload", files={"scan": ("scan.pdf", b"%PDF-1.4", "application/pdf")}
            )
            assert resp.status_code == 200
            paper_id = resp.json()["paperId"]
            row = _settle(paper_repo, paper_id)
    finally:
        bus.unsubscribe(EventType.WARNING, _capture)

    assert COVER_READ_FAILED_MESSAGE in warnings
    assert not any("detection exploded" in w for w in warnings)
    assert storage_backend.download(settings.storage.bucket, row.storage_path) == b"%PDF-1.4"


# ---------------------------------------------------------------------------
# Grading console.
# ---------------------------------------------------------------------------


def test_grade_paper_forwards_marking_options(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both flags must reach ``correct_paper``, not merely exist in settings.

    A test of the default alone cannot detect an unreachable flag; US-005b's
    original criteria passed while nothing could turn the gate on.
    """
    from lemely.runtime.config import IntegritySettings, MarkingOptions
    from lemely.web.services import grading as grading_service

    seen: dict[str, object] = {}

    def _spy(**kwargs: object) -> None:
        seen.update(kwargs)
        raise _StopForTest

    monkeypatch.setattr(grading_service, "correct_paper", _spy)
    opts = MarkingOptions(equivalence_gate=True, ecf_substitution=True)
    with pytest.raises(_StopForTest):
        grading_service.grade_paper(
            _scheme(), {}, integrity_settings=IntegritySettings(), options=opts
        )
    assert seen["options"] == opts


def test_grade_paper_defaults_marking_options_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from lemely.runtime.config import IntegritySettings, MarkingOptions
    from lemely.web.services import grading as grading_service

    seen: dict[str, object] = {}

    def _spy(**kwargs: object) -> None:
        seen.update(kwargs)
        raise _StopForTest

    monkeypatch.setattr(grading_service, "correct_paper", _spy)
    with pytest.raises(_StopForTest):
        grading_service.grade_paper(_scheme(), {}, integrity_settings=IntegritySettings())
    assert seen["options"] == MarkingOptions()


def test_upload_with_mark_scheme_grades_instead_of_stalling_at_queued(
    client: TestClient,
    settings: Settings,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A scan uploaded *with* a mark scheme grades end to end.

    The regression this pins: ``upload_paper`` used to write the scheme PDF to
    disk under the teacher's own filename and then build the paper record
    without pointing at it, so the resolver could never find it and every
    uploaded paper stalled at "no mark scheme" instead of grading. This test
    goes through the real HTTP upload route, as a teacher does, and waits for
    the background job the upload started (D6.13) rather than a stream.
    """
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    report = _report(needs_review=False, grade="A")
    scheme = _scheme()
    marked_with: dict[str, object] = {}

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: scheme)
    monkeypatch.setattr(grading_service, "extract_answers", lambda *_a, **_k: {"5b": "42"})

    def _grade(mark_scheme: object, _extracted: object, **_kwargs: object) -> AccuracyReport:
        marked_with["scheme"] = mark_scheme
        marked_with["scan_path"] = _kwargs.get("scan_path")
        return report

    monkeypatch.setattr(grading_service, "grade_paper", _grade)

    resp = client.post(
        "/api/papers/upload",
        files={
            "scan": ("scan.pdf", b"%PDF-1.4 scan", "application/pdf"),
            # A realistic teacher filename: nothing like "mark_scheme.pdf".
            "mark_scheme": ("0625_s20_ms_31.pdf", b"%PDF-1.4 scheme", "application/pdf"),
        },
    )
    assert resp.status_code == 200
    paper_id = resp.json()["paperId"]

    # Saved under the fixed sibling key `resolve_mark_scheme` looks for, not
    # the client basename — otherwise the resolver could never find it.
    seeded = paper_repo.get(uuid.UUID(paper_id))
    assert seeded is not None
    assert seeded.scheme_storage_path is not None
    assert seeded.scheme_storage_path.endswith("/mark_scheme.pdf")
    assert storage_backend.download(settings.storage.bucket, seeded.scheme_storage_path) == (
        b"%PDF-1.4 scheme"
    )

    row = _settle(paper_repo, paper_id)
    assert row.error is None

    # The resolved scheme is what actually reached the marker.
    assert marked_with["scheme"] is scheme
    # The scan reaches grade_paper, which rasterises it for adjudication (sub-project C P4).
    assert isinstance(marked_with["scan_path"], Path)

    # The paper left the queue, and the console's counters move with it.
    assert teacher._row_kind(row) == "graded"
    assert row.report == report
    counts = {tab["id"]: tab["count"] for tab in client.get("/api/papers").json()["tabs"]}
    assert counts == {"all": "1", "processing": "0", "review": "1", "waiting": "0", "released": "0"}


def test_grade_reports_worker_failure_as_an_error_frame(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crash inside the grading worker ends the paper at ``failed`` with the reason.

    Marking now starts at upload rather than behind a stream a browser has to
    hold open (D6.13/DS14 — ``POST /papers/{id}/grade`` is deleted), so there
    is no separate stream response left to inspect for the failure; the
    worker's own ``except`` in ``_run_grading_job`` is the only place this is
    recorded, and a polling ``GET /papers/{id}`` is how a client learns it.
    Overlaps ``test_failed_grade_is_terminal_and_carries_the_reason`` in
    substance now that both read the same terminal state; kept as its own
    test because it pins a distinct trigger (a crash specifically inside
    ``extract_answers`` on an attached-scheme upload) rather than merge it in.
    """
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    def _boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("gemini exploded")

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", _boom)

    resp = client.post(
        "/api/papers/upload",
        files={
            "scan": ("scan.pdf", b"%PDF-1.4 scan", "application/pdf"),
            "mark_scheme": ("ms.pdf", b"%PDF-1.4 scheme", "application/pdf"),
        },
    )
    paper_id = resp.json()["paperId"]

    row = _settle(paper_repo, paper_id)
    assert row.error == teacher.GRADING_FAILED_MESSAGE
    assert client.get(f"/api/papers/{paper_id}").json()["error"] == row.error


# ---------------------------------------------------------------------------
# Background grading job (D6.13).
#
# The defect these pin, in one sentence: ``upload_paper`` ran a ~60s synchronous
# Gemini metadata call inside an ``async def`` endpoint, blocking uvicorn's only
# event loop for its whole duration, so the browser's upload ``fetch`` never
# returned and every uploaded paper sat at "Queued" forever with no
# marking request ever issued. Detection is now deferred into a background
# job that also owns the grading run, so the outcome no longer depends on a
# client holding a connection open — and (this task) that job runs against
# ``teacher_papers``/object storage rather than process memory, so any
# instance can answer a polled route and a restart loses nothing mid-run.
# ---------------------------------------------------------------------------


def _settle(
    paper_repo: TeacherPaperRepository, paper_id: str, timeout: float = 15.0
) -> TeacherPaperRow:
    """Block until the grading pool has drained the run for ``paper_id``, then return its row.

    ``_grading_pool`` (spec §4.2/DS13) has exactly one worker, so a barrier
    task submitted after the real job is guaranteed to run only once every
    job queued ahead of it — including the one this test triggered — has
    finished. This replaces the old ``entry.job.result()`` wait: the job is
    now submitted from inside the route rather than handed back to a caller
    with a ``Future`` to hold.
    """
    teacher._grading_pool.submit(lambda: None).result(timeout=timeout)
    row = paper_repo.get(uuid.UUID(paper_id))
    assert row is not None
    return row


def _upload(client: TestClient, *, scheme: bool = True, name: str = "scan.pdf") -> str:
    """Upload a scan (+ optional mark scheme) and return the new paper id."""
    files: dict[str, tuple[str, bytes, str]] = {"scan": (name, b"%PDF-1.4 scan", "application/pdf")}
    if scheme:
        files["mark_scheme"] = ("0625_s20_ms_31.pdf", b"%PDF-1.4 scheme", "application/pdf")
    resp = client.post("/api/papers/upload", files=files)
    assert resp.status_code == 200
    return str(resp.json()["paperId"])


@contextlib.contextmanager
def _key_client(
    settings: Settings,
    history_store: HistoryStore,
    gemini_client: MagicMock,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    corpus_repo: SchemeCorpusRepository,
    teacher_user: uuid.UUID,
) -> Iterator[TestClient]:
    """A ``client`` whose settings carry an API key, so detection actually runs.

    The shared ``client`` fixture deliberately has none — most teacher routes
    must work without one — but every metadata-detection test needs the branch
    that a configured key opens.
    """
    app = create_app()
    key_settings = _key_settings(settings)
    app.dependency_overrides[get_settings] = lambda: key_settings
    app.dependency_overrides[get_history_store] = lambda: history_store
    app.dependency_overrides[get_gemini_client] = lambda: gemini_client
    app.dependency_overrides[get_teacher_paper_repo] = lambda: paper_repo
    app.dependency_overrides[get_storage_backend] = lambda: storage_backend
    app.dependency_overrides[get_scheme_corpus_repo] = lambda: corpus_repo
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(teacher_user), role="teacher"
    )
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def test_upload_does_not_wait_on_metadata_detection(
    settings: Settings,
    history_store: HistoryStore,
    gemini_client: MagicMock,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    corpus_repo: SchemeCorpusRepository,
    teacher_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The upload request returns without waiting on the Gemini detection call.

    This is the event-loop block itself, reproduced: detection is pinned open on
    an ``Event`` and the upload must still answer promptly. Before the fix the
    extractor ran inline in the ``async def`` handler, so the request could not
    complete until detection did — 60s in production, and the whole process was
    unresponsive for every one of them.
    """
    release = threading.Event()
    detected = ExamMetadata(
        subject_code="0625", paper_number=3, paper_variant=1, session_month="May/June"
    )

    class _SlowExtractor:
        def __init__(self, _client: object) -> None: ...

        # Every upload is a batch of one, so its exam is read with its cover.
        def read_cover(self, _scan_path: object, *, pages: int) -> CoverRead:
            release.wait(timeout=10)
            return CoverRead(metadata=detected, candidate_name=None)

    monkeypatch.setattr(teacher, "ScanMetadataExtractor", _SlowExtractor)

    with _key_client(
        settings,
        history_store,
        gemini_client,
        paper_repo,
        storage_backend,
        corpus_repo,
        teacher_user,
    ) as local:
        started = time.monotonic()
        paper_id = _upload(local, scheme=False)
        elapsed = time.monotonic() - started

        release.set()
        _settle(paper_repo, paper_id)

    # Generous by two orders of magnitude against the real 60s call, and still
    # decisive against the 10s the extractor above is pinned for.
    assert elapsed < 3.0, f"upload blocked {elapsed:.1f}s on detection"


def test_upload_grades_without_the_client_ever_asking(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Uploading is enough to get a paper graded — no further request required.

    The console's browser tab is not what drives marking any more. This is the
    "queued indefinitely" symptom: the client never reached ``runGrading()``, so
    with the old client-driven design nothing on the server ever marked it.
    """
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    report = _report(needs_review=False, grade="A")
    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", lambda *_a, **_k: {"5b": "42"})
    monkeypatch.setattr(grading_service, "grade_paper", lambda *_a, **_k: report)

    paper_id = _upload(client)
    row = _settle(paper_repo, paper_id)

    assert teacher._row_kind(row) == "graded"
    assert row.report == report
    counts = {tab["id"]: tab["count"] for tab in client.get("/api/papers").json()["tabs"]}
    assert counts == {"all": "1", "processing": "0", "review": "1", "waiting": "0", "released": "0"}


def test_console_upload_writes_no_history_record(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    history_store: HistoryStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A console-uploaded paper is attributed to nobody, so nothing is persisted.

    ``TeacherPaper.student_id`` is always null today (D1.12): no teacher may
    bind a scan to a student account without the class↔student ownership
    model, so there is nobody to record a history entry for.
    ``_run_grading_job`` calls ``grade_paper`` with ``student_id=None,
    history_store=None`` unconditionally — not merely "whatever the paper's
    ``student_id`` happens to be" — which this test pins directly.
    """
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    report = _report(needs_review=False, grade="A")
    seen: dict[str, object] = {}

    def _grade(*_a: object, **kwargs: object) -> AccuracyReport:
        seen["student_id"] = kwargs.get("student_id")
        seen["history_store"] = kwargs.get("history_store")
        return report

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", lambda *_a, **_k: {"5b": "42"})
    monkeypatch.setattr(grading_service, "grade_paper", _grade)

    paper_id = _upload(client)
    row = _settle(paper_repo, paper_id)

    assert teacher._row_kind(row) == "graded"
    assert row.report == report
    # Both belt and braces: no id to record under, and no store handed over.
    assert seen["student_id"] is None
    assert seen["history_store"] is None
    assert history_store.list_students() == []
    # The marks are still reachable — they just live on the paper, not a student.
    assert client.get(f"/api/papers/{paper_id}").json()["awardedMarks"] == 2


def test_grading_job_passes_marking_options_from_settings(
    client: TestClient,
    settings: Settings,
    paper_repo: TeacherPaperRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The teacher grading job forwards ``settings.grading.marking_options()``.

    Copies ``test_console_upload_writes_no_history_record``'s arrangement
    (patch ``resolve_mark_scheme``/``extract_answers``/``grade_paper``, upload,
    settle) but turns both flags on and asserts the ``options`` kwarg
    ``grade_paper`` received.

    Deliberately does NOT follow the env-var + ``deps.reset_singletons()``
    recipe: this file's ``client`` fixture overrides FastAPI's
    ``get_settings`` dependency directly with the ``settings`` fixture object
    (see the ``client`` fixture above), which never calls the real,
    ``lru_cache``d ``lemely.web.deps.get_settings()`` at all -- so an env var
    change and a singleton-cache reset would have no path to this route's
    ``settings``. The override is swapped for one carrying the flags instead,
    the same way ``_key_settings``/``_key_client`` swap in a dummy API key.
    """
    from lemely.runtime.config import MarkingOptions
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    report = _report(needs_review=False, grade="A")
    seen: dict[str, object] = {}

    def _grade(*_a: object, **kwargs: object) -> AccuracyReport:
        seen["options"] = kwargs.get("options")
        return report

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", lambda *_a, **_k: {"5b": "42"})
    monkeypatch.setattr(grading_service, "grade_paper", _grade)

    marking_settings = settings.model_copy(
        update={
            "grading": settings.grading.model_copy(
                update={"equivalence_gate": True, "ecf_substitution": True}
            )
        }
    )
    client.app.dependency_overrides[get_settings] = lambda: marking_settings  # type: ignore[union-attr]

    paper_id = _upload(client)
    row = _settle(paper_repo, paper_id)

    assert teacher._row_kind(row) == "graded"
    assert seen["options"] == MarkingOptions(equivalence_gate=True, ecf_substitution=True)


def test_grading_job_passes_integrity_settings_from_settings(
    client: TestClient,
    settings: Settings,
    paper_repo: TeacherPaperRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#259, second caller: ``_run_grading_job`` called ``grade_paper``
    without ``integrity_settings``, so a console paper was checked under the
    defaults whatever ``[integrity]`` said; the student upload passes it.
    Same arrangement as the marking-options test above."""
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    report = _report(needs_review=False, grade="A")
    seen: dict[str, object] = {}

    def _grade(*_a: object, **kwargs: object) -> AccuracyReport:
        seen["integrity_settings"] = kwargs.get("integrity_settings")
        return report

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", lambda *_a, **_k: {"5b": "42"})
    monkeypatch.setattr(grading_service, "grade_paper", _grade)

    integrity_settings = settings.model_copy(
        update={"integrity": settings.integrity.model_copy(update={"plagiarism_enabled": False})}
    )
    client.app.dependency_overrides[get_settings] = lambda: integrity_settings  # type: ignore[union-attr]

    paper_id = _upload(client)
    row = _settle(paper_repo, paper_id)

    assert teacher._row_kind(row) == "graded"
    assert seen["integrity_settings"] is integrity_settings.integrity
    assert seen["integrity_settings"].plagiarism_enabled is False  # type: ignore[attr-defined]


def test_progress_tracker_survives_another_streams_end_of_stream(
    paper_repo: TeacherPaperRepository, teacher_user: uuid.UUID
) -> None:
    """One paper's stream closing must not freeze the next paper's counter.

    ``EventBus.publish_done`` puts its ``None`` sentinel on *every* subscriber
    queue, so the obvious "stop on None" tracker loop stops on somebody else's
    end-of-stream too. With a single grading worker that is a real ordering: job
    A finishes, the pool starts job B (and its tracker), and only then does the
    SSE stream still attached to A wake up and publish done. B's stage would go
    on advancing while its per-question counter sat frozen.
    """
    from lemely.runtime.events import EventType, bus

    pid = uuid.uuid4()
    paper_repo.create(
        paper_id=pid,
        uploaded_by=teacher_user,
        storage_path=f"teacher/{teacher_user}/{pid.hex}/scan.pdf",
        scheme_storage_path=None,
        original_filename="scan.pdf",
        content_type="application/pdf",
        byte_size=10,
    )

    q = bus.subscribe_queue()
    stop = threading.Event()
    tracker = threading.Thread(
        target=teacher._track_progress, args=(paper_repo, pid, q, stop), daemon=True
    )
    tracker.start()
    try:
        bus.publish_done()  # a different stream ending
        bus.publish(EventType.MARKING_PROGRESS, question_id="3a", index=7, total=22)

        deadline = time.monotonic() + 5.0
        row = paper_repo.get(pid)
        while (row is None or row.progress is None) and time.monotonic() < deadline:
            time.sleep(0.02)
            row = paper_repo.get(pid)
        assert row is not None
        assert row.progress == (7, 22), "tracker stopped on a foreign end-of-stream"
        assert row.stage == "mark"
    finally:
        bus.unsubscribe_queue(q)
        stop.set()
        tracker.join(timeout=5)


def test_paper_being_marked_reports_processing_not_queued(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A paper mid-run reads "Processing"; "Queued" is reserved for waiting work."""
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    release = threading.Event()
    report = _report(needs_review=False, grade="A")

    def _slow_grade(*_a: object, **_k: object) -> AccuracyReport:
        release.wait(timeout=10)
        return report

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", lambda *_a, **_k: {"5b": "42"})
    monkeypatch.setattr(grading_service, "grade_paper", _slow_grade)

    paper_id = _upload(client)

    deadline = time.monotonic() + 10.0
    card: dict[str, object] = {}
    while time.monotonic() < deadline:
        card = client.get("/api/papers").json()["papers"][0]
        if card["kind"] == "processing":
            break
        time.sleep(0.02)
    else:  # pragma: no cover - only on a genuinely stuck job
        pytest.fail("paper never reported kind=processing while being marked")

    assert card["status"] == "Processing"

    release.set()
    assert teacher._row_kind(_settle(paper_repo, paper_id)) == "graded"


def test_failed_grade_is_terminal_and_carries_a_fixed_sentence(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A crashed run ends at ``failed`` with a fixed sentence, not back at queued.

    The sentence is fixed because an exception's text can carry the student's answers.

    A paper that can never progress must say so. Left at "Queued" it is
    indistinguishable from one still waiting its turn, which is exactly the
    unexplained-forever state this whole change exists to remove.
    """
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    def _boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("gemini exploded")

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", _boom)

    paper_id = _upload(client)
    row = _settle(paper_repo, paper_id)

    assert teacher._row_kind(row) == "failed"
    assert row.error == teacher.GRADING_FAILED_MESSAGE

    card = client.get("/api/papers").json()["papers"][0]
    assert card["kind"] == "failed"
    detail = client.get(f"/api/papers/{paper_id}")
    assert detail.json()["error"] == teacher.GRADING_FAILED_MESSAGE
    assert "gemini exploded" not in detail.text


@pytest.mark.usefixtures("sandboxed")
def test_a_worker_failure_in_extraction_never_reaches_the_paper_row(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#260 (Task 10 review item 2): when the extraction worker fails, the
    failed row says the fixed grading-failed sentence, never the child's
    exception text (neither the worker's own sentence nor anything else)."""
    from lemely.io import rasterise
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(
        grading_service,
        "extract_answers",
        lambda scan_path, *_a, **_k: rasterise.rasterise_scan_to_pages(scan_path),
    )
    monkeypatch.setattr(rasterise, "SCAN_PAGES_TARGET", "tests.sandbox_targets.boom")

    paper_id = _upload(client)
    row = _settle(paper_repo, paper_id)

    assert teacher._row_kind(row) == "failed"
    assert row.error == teacher.GRADING_FAILED_MESSAGE
    detail = client.get(f"/api/papers/{paper_id}")
    assert detail.json()["error"] == row.error
    assert "DISTINCTIVE" not in detail.text


def test_paper_without_a_resolvable_scheme_does_not_sit_queued(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No scheme anywhere is a terminal, explained state — not a silent queue."""
    from lemely.web.routers import student as student_router

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: None)

    row = _settle(paper_repo, _upload(client, scheme=False))

    assert teacher._row_kind(row) == "failed"
    assert row.error is not None
    assert "mark scheme" in row.error.lower()


def test_a_failed_papers_sentence_stays_visible_to_a_client_polling_later(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A client that only checks in after the run has already failed still learns it did.

    With grading started at upload rather than behind a stream a browser must
    hold open (DS14 deletes ``POST /papers/{id}/grade``), a caller can poll
    long after the run is over — the failure has to survive on the row for
    that caller too, not just one that happened to be watching live. Its
    sentence is fixed: the exception text can carry the student's answers.
    """
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    def _boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("gemini exploded")

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", _boom)

    paper_id = _upload(client)
    _settle(paper_repo, paper_id)  # the run is definitively over before we ask

    body = client.get(f"/api/papers/{paper_id}").json()
    assert body["kind"] == "failed"
    assert body["error"] == teacher.GRADING_FAILED_MESSAGE


def test_paper_detail_reports_live_pipeline_instead_of_409(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An in-flight paper has a real pipeline, so a page refresh keeps the stepper.

    ``GET /papers/{id}`` used to 409 until a report existed, so the console's
    Pipeline panel had nothing to render after a reload and the stepper simply
    vanished — the run was still going, the screen just could not say so.
    """
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    release = threading.Event()
    report = _report(needs_review=False, grade="A")

    def _slow_grade(*_a: object, **_k: object) -> AccuracyReport:
        release.wait(timeout=10)
        return report

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", lambda *_a, **_k: {"5b": "42"})
    monkeypatch.setattr(grading_service, "grade_paper", _slow_grade)

    paper_id = _upload(client)

    deadline = time.monotonic() + 10.0
    resp = client.get(f"/api/papers/{paper_id}")
    while time.monotonic() < deadline:
        resp = client.get(f"/api/papers/{paper_id}")
        if resp.status_code == 200 and resp.json()["kind"] == "processing":
            break
        time.sleep(0.02)
    else:  # pragma: no cover - only on a genuinely stuck job
        pytest.fail("paper detail never served a live pipeline while processing")

    body = resp.json()
    assert body["awardedMarks"] is None
    assert body["questions"] == []
    states = [step["state"] for step in body["pipeline"]]
    assert "active" in states, body["pipeline"]
    assert states[0] == "done", "the scan is on disk, so ingestion is genuinely done"

    release.set()
    _settle(paper_repo, paper_id)
    assert client.get(f"/api/papers/{paper_id}").json()["awardedMarks"] == 2


def test_paper_waiting_for_the_run_slot_says_so_in_its_pipeline(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A teacher run whose extraction waits for the process's one marking-run
    slot (#260, #271) shows the extract step active with "Waiting for another
    paper", not a bare spinner; the moment it holds the slot, the dequeue event
    puts the step back to plain "extract", without waiting for the run's next
    event (the scan render comes first, up to 33 s)."""
    from lemely.io import run_cap
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    resumed = threading.Event()
    finish = threading.Event()

    def _extract(*_a: object, **_k: object) -> dict[str, str]:
        # What GeminiAnswerExtractor.__call__ does: the whole extraction under
        # the slot. The scan render that follows publishes nothing, so the
        # slot's own dequeue event is the only thing that can clear "queued".
        with run_cap.marking_run_slot():
            resumed.set()
            finish.wait(timeout=10)
            return {"5b": "42"}

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", _extract)
    monkeypatch.setattr(
        grading_service, "grade_paper", lambda *_a, **_k: _report(needs_review=False, grade="A")
    )

    def _extract_step(paper_id: str) -> dict[str, str]:
        body = client.get(f"/api/papers/{paper_id}").json()
        (step,) = [s for s in body["pipeline"] if s["label"] == "Handwriting read"]
        return step

    with run_cap.marking_run_slot():  # another paper's run holds the slot
        paper_id = _upload(client)
        deadline = time.monotonic() + 10.0
        step = _extract_step(paper_id)
        while step["count"] != "Waiting for another paper" and time.monotonic() < deadline:
            time.sleep(0.02)
            step = _extract_step(paper_id)
        assert step == {
            "label": "Handwriting read",
            "count": "Waiting for another paper",
            "state": "active",
        }
        waiting = paper_repo.get(uuid.UUID(paper_id))
        assert waiting is not None and waiting.stage == "queued"

    try:
        assert resumed.wait(timeout=10), "the run never took the slot"
        deadline = time.monotonic() + 10.0
        row = paper_repo.get(uuid.UUID(paper_id))
        while row is not None and row.stage == "queued" and time.monotonic() < deadline:
            time.sleep(0.02)
            row = paper_repo.get(uuid.UUID(paper_id))
        assert row is not None and row.stage == "extract"
        assert _extract_step(paper_id) == {
            "label": "Handwriting read",
            "count": "",
            "state": "active",
        }
    finally:
        finish.set()
    assert teacher._row_kind(_settle(paper_repo, paper_id)) == "graded"


def test_a_row_queued_for_the_run_slot_is_alive_and_not_lost_while_it_waits(
    pg_sessionmaker: sessionmaker[Session],
    teacher_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A teacher run waiting for the marking-run slot is heard from every
    heartbeat: its tracker writes the row each time, so ``updated_at`` stays
    inside the stale window and the row is neither shown as a lost run nor
    claimable for a second, duplicate run. Without the heartbeat the single
    queued write goes stale and both happen."""
    from lemely.io import run_cap
    from lemely.runtime.events import bus

    repo = TeacherPaperRepository(pg_sessionmaker, stale_after=timedelta(seconds=2.0))
    pid = uuid.uuid4()
    repo.create(
        paper_id=pid,
        uploaded_by=teacher_user,
        storage_path=f"teacher/{teacher_user}/{pid.hex}/scan.pdf",
        scheme_storage_path=None,
        original_filename="scan.pdf",
        content_type="application/pdf",
        byte_size=10,
    )
    assert repo.claim_run(pid)
    monkeypatch.setattr(run_cap, "_slots", threading.BoundedSemaphore(run_cap.MAX_CONCURRENT_RUNS))
    monkeypatch.setattr(run_cap, "QUEUED_HEARTBEAT_SECONDS", 0.2)

    def wait_for_the_slot() -> None:
        with run_cap.marking_run_slot():
            pass

    q = bus.subscribe_queue()
    stop = threading.Event()
    tracker = threading.Thread(
        target=teacher._track_progress, args=(repo, pid, q, stop), daemon=True
    )
    tracker.start()
    waiter = threading.Thread(target=wait_for_the_slot, daemon=True)
    try:
        with run_cap.marking_run_slot():  # another paper's run holds the slot
            waiter.start()
            deadline = time.monotonic() + 10.0
            row = repo.get(pid)
            while row is not None and row.stage != "queued" and time.monotonic() < deadline:
                time.sleep(0.02)
                row = repo.get(pid)
            assert row is not None and row.stage == "queued"
            # Two stale windows of waiting: only a heartbeat keeps it alive.
            end = time.monotonic() + 4.0
            while time.monotonic() < end:
                row = repo.get(pid)
                assert row is not None
                assert not row.stale, "a queued run was reported as lost"
                assert not repo.claim_run(pid), "a queued run could be claimed twice"
                time.sleep(0.1)
    finally:
        bus.unsubscribe_queue(q)
        stop.set()
        tracker.join(timeout=5)
        waiter.join(timeout=5)


def test_a_dead_row_frozen_while_queued_does_not_claim_to_be_waiting(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """A run that died while queued (its row is stale, so shown as a lost run)
    stops on the extract step with no "Waiting for another paper" counter: it
    is not waiting for anything."""
    pid = _seed_graded_paper(paper_repo, storage_backend, teacher_user, _report())
    paper_repo.claim_run(uuid.UUID(pid))
    paper_repo.set_stage(uuid.UUID(pid), "queued")
    with pg_sessionmaker.begin() as s:
        s.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == uuid.UUID(pid))
            .values(updated_at=datetime.now(UTC) - timedelta(hours=1))
        )

    body = client.get(f"/api/papers/{pid}").json()

    assert body["kind"] == "failed"
    (step,) = [s for s in body["pipeline"] if s["label"] == "Handwriting read"]
    assert step == {"label": "Handwriting read", "count": "", "state": "idle"}


@pytest.mark.usefixtures("in_process_sandbox")
def test_upload_scheme_storage_failure_is_a_503_without_the_backends_text(
    client: TestClient,
    corpus_repo: SchemeCorpusRepository,
    storage_backend: FakeStorageBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The backend's message can name the bucket and key; the client gets a
    fixed text, and the cause is logged."""
    _patch_parser_to_return(monkeypatch, _scheme())

    def refuse(*_a: object, **_k: object) -> None:
        raise ExternalServiceError("denied on gs://secret-bucket/schemes/key")

    monkeypatch.setattr(storage_backend, "upload", refuse)

    with structlog.testing.capture_logs() as logs:
        resp = client.post(
            "/api/schemes",
            files={"scheme_pdf": ("same.pdf", b"%PDF-1.4 v1", "application/pdf")},
        )

    assert resp.status_code == 503
    assert resp.json() == {"detail": "Storing the mark scheme PDF failed. Try again in a moment."}
    assert "secret-bucket" not in resp.text
    (failed,) = [e for e in logs if e["event"] == "scheme_pdf_store_failed"]
    assert "secret-bucket" in failed["error"]


def test_unknown_paper_detail_is_still_404(client: TestClient) -> None:
    """Serving live state for known papers must not turn an unknown id into a 200."""
    assert client.get("/api/papers/nope").status_code == 404


def test_paper_of_another_teacher_is_404(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """DS11: a paper another teacher uploaded is invisible — 404, not 403.

    Unknown and not-visible are made indistinguishable on purpose (never an
    existence oracle), and it must not show up in the list either.
    """
    other = uuid.uuid4()
    with pg_sessionmaker.begin() as s:
        s.add(User(id=other, email=f"{other.hex}@example.com", role=Role.teacher))
    pid = _seed_graded_paper(paper_repo, storage_backend, other, _report())

    assert client.get(f"/api/papers/{pid}").status_code == 404
    assert client.get("/api/papers").json()["papers"] == []


def test_stale_processing_paper_renders_as_failed_with_retry(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """A ``processing`` row whose worker died renders as ``failed`` with a retry.

    ``updated_at`` is the run's only liveness signal (spec §4.2): a row stuck
    in ``processing`` for longer than the stale window is a dead run, not one
    still going, and the console must say so rather than promise a "still
    marking" that nothing is behind any more.
    """
    pid = _seed_graded_paper(paper_repo, storage_backend, teacher_user, _report())
    paper_repo.claim_run(uuid.UUID(pid))
    with pg_sessionmaker.begin() as s:
        s.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == uuid.UUID(pid))
            .values(updated_at=datetime.now(UTC) - timedelta(hours=1))
        )

    body = client.get(f"/api/papers/{pid}").json()
    assert body["kind"] == "failed"
    assert "lost" in body["error"]


def test_regrade_requeues_a_failed_paper(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retrying a failed paper runs it again and can succeed the second time.

    Without this a ``failed`` paper is a dead end — which would make the new
    terminal state worse than the old "queued forever" it replaces, not better.
    """
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    report = _report(needs_review=False, grade="A")
    attempts = {"n": 0}

    def _flaky(*_a: object, **_k: object) -> dict[str, str]:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("gemini exploded")
        return {"5b": "42"}

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", _flaky)
    monkeypatch.setattr(grading_service, "grade_paper", lambda *_a, **_k: report)

    paper_id = _upload(client)
    assert teacher._row_kind(_settle(paper_repo, paper_id)) == "failed"

    assert client.post(f"/api/papers/{paper_id}/regrade").status_code == 202
    row = _settle(paper_repo, paper_id)

    assert teacher._row_kind(row) == "graded"
    assert row.error is None
    assert attempts["n"] == 2


def test_regrade_does_not_start_a_second_run_over_one_in_flight(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Leaning on Retry cannot double-mark one scan (or double-charge for it)."""
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    release = threading.Event()
    runs = {"n": 0}
    report = _report(needs_review=False, grade="A")

    def _slow_extract(*_a: object, **_k: object) -> dict[str, str]:
        runs["n"] += 1
        release.wait(timeout=10)
        return {"5b": "42"}

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", _slow_extract)
    monkeypatch.setattr(grading_service, "grade_paper", lambda *_a, **_k: report)

    paper_id = _upload(client)

    deadline = time.monotonic() + 10.0
    while runs["n"] == 0 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert runs["n"] == 1, "the upload's own job never started"

    for _ in range(3):
        assert client.post(f"/api/papers/{paper_id}/regrade").status_code == 202

    release.set()
    assert teacher._row_kind(_settle(paper_repo, paper_id)) == "graded"
    assert runs["n"] == 1, "a second marking run was started over one already going"


def test_regrade_of_a_graded_paper_does_not_report_the_old_marks_as_final(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A regrade in flight reads as ``processing``, never as the old ``graded``.

    ``claim_run`` does not clear ``report_json``, so a previously-graded row
    keeps its old report while ``status`` moves back to ``processing``. If
    :func:`~lemely.web.routers.teacher._row_kind` looked at the report alone,
    a client polling mid-regrade would be shown last run's marks as though
    they were final — the exact "one source of truth, derived at read time"
    failure spec section 4.2 warns about. Seeding a ``complete`` row and
    blocking the grader is the only way to reach that window.
    """
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    release = threading.Event()
    started = threading.Event()

    def _blocked_extract(*_a: object, **_k: object) -> dict[str, str]:
        started.set()
        release.wait(timeout=10)
        return {"5b": "42"}

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", _blocked_extract)
    monkeypatch.setattr(
        grading_service, "grade_paper", lambda *_a, **_k: _report(needs_review=False, grade="B")
    )

    paper_id = _seed_graded_paper(
        paper_repo, storage_backend, teacher_user, _report(needs_review=False, grade="A")
    )
    assert client.get(f"/api/papers/{paper_id}").json()["kind"] == "graded"

    assert client.post(f"/api/papers/{paper_id}/regrade").status_code == 202
    assert started.wait(timeout=10), "the regrade job never started"

    # The window under test: old report still on the row, status now processing.
    assert client.get(f"/api/papers/{paper_id}").json()["kind"] == "processing"

    release.set()
    assert teacher._row_kind(_settle(paper_repo, paper_id)) == "graded"


def test_regrade_unknown_paper_404(client: TestClient) -> None:
    """Regrading an unknown paper is a 404 before any work begins.

    Replaces ``test_grade_unknown_paper_404``: ``POST /papers/{id}/grade`` is
    deleted (DS14), and ``regrade`` is the surviving route that triggers a
    marking run, so this is where that "unknown id, no work started" guarantee
    now lives.
    """
    assert client.post("/api/papers/nope/regrade").status_code == 404


# ---------------------------------------------------------------------------
# Card identity: name and preview.
# ---------------------------------------------------------------------------


def test_card_name_is_the_detected_paper_label(
    settings: Settings,
    history_store: HistoryStore,
    gemini_client: MagicMock,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    corpus_repo: SchemeCorpusRepository,
    teacher_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once detected, a card is named for the paper — not the server-side uuid."""
    from lemely.web.routers import student as student_router

    detected = ExamMetadata(
        subject_code="0625",
        paper_number=3,
        paper_variant=1,
        session_month="May/June",
        session_year=2020,
    )

    class _Extractor:
        def __init__(self, _client: object) -> None: ...

        # Every upload is a batch of one, so its exam is read with its cover.
        def read_cover(self, _scan_path: object, *, pages: int) -> CoverRead:
            return CoverRead(metadata=detected, candidate_name=None)

    monkeypatch.setattr(teacher, "ScanMetadataExtractor", _Extractor)
    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: None)

    with _key_client(
        settings,
        history_store,
        gemini_client,
        paper_repo,
        storage_backend,
        corpus_repo,
        teacher_user,
    ) as local:
        paper_id = _upload(local, scheme=False)
        _settle(paper_repo, paper_id)
        name = local.get("/api/papers").json()["papers"][0]["name"]

    assert re.fullmatch(r"Paper 3 V1 May/June 2020 - \d{4}-\d{2}-\d{2}", name), name


def test_card_name_falls_back_to_the_uploaded_filename(
    client: TestClient, paper_repo: TeacherPaperRepository
) -> None:
    """Before detection lands there is no label to render, so show the filename.

    Never the uuid: the teacher chose the filename and can recognise it, which
    is the whole point of the card.
    """
    paper_id = _upload(client, scheme=False, name="0625_s20_qp_31.pdf")
    card = next(p for p in client.get("/api/papers").json()["papers"] if p["id"] == paper_id)
    assert card["name"] == "0625_s20_qp_31.pdf"
    _settle(paper_repo, paper_id)


def test_preview_renders_page_one_as_png(client: TestClient) -> None:
    """The card thumbnail is the real scan, rendered server-side."""
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Question 1")
    pdf_bytes: bytes = doc.tobytes()
    doc.close()

    resp = client.post(
        "/api/papers/upload",
        files={"scan": ("scan.pdf", pdf_bytes, "application/pdf")},
    )
    paper_id = resp.json()["paperId"]

    preview = client.get(f"/api/papers/{paper_id}/preview")
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/png"
    assert preview.content.startswith(b"\x89PNG\r\n\x1a\n")


def test_preview_of_an_image_upload_still_succeeds(client: TestClient) -> None:
    """Fix round 1, Important 1: `get_paper_preview` now runs
    `check_pdf_page_content` on every stored scan, image uploads included --
    `page.get_contents()` asserts on a document pymupdf opened as an image,
    not a PDF, so a PNG/JPEG paper's preview must not turn into a 422."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(buf, "PNG")

    resp = client.post(
        "/api/papers/upload",
        files={"scan": ("scan.png", buf.getvalue(), "image/png")},
    )
    assert resp.status_code == 200
    paper_id = resp.json()["paperId"]

    preview = client.get(f"/api/papers/{paper_id}/preview")
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/png"
    assert preview.content.startswith(b"\x89PNG\r\n\x1a\n")


def test_preview_of_a_jpeg_upload_still_succeeds(client: TestClient) -> None:
    """Fix round 2, minor 2: the same guard covers every non-PDF format the
    console accepts, not just PNG."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (100, 100), "white").save(buf, "JPEG")

    resp = client.post(
        "/api/papers/upload",
        files={"scan": ("scan.jpg", buf.getvalue(), "image/jpeg")},
    )
    assert resp.status_code == 200
    paper_id = resp.json()["paperId"]

    preview = client.get(f"/api/papers/{paper_id}/preview")
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/png"
    assert preview.content.startswith(b"\x89PNG\r\n\x1a\n")


def _seed_stored_scan(
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
    scan: bytes,
    *,
    content_type: str,
    name: str,
) -> uuid.UUID:
    """Store ``scan`` as a paper's upload directly, as a scan stored earlier would be."""
    paper_id = uuid.uuid4()
    key = f"teacher/{teacher_user}/{paper_id.hex}/{name}"
    storage_backend.upload(settings.storage.bucket, key, scan, content_type)
    paper_repo.create(
        paper_id=paper_id,
        uploaded_by=teacher_user,
        storage_path=key,
        scheme_storage_path=None,
        original_filename=name,
        content_type=content_type,
        byte_size=len(scan),
    )
    return paper_id


#: The longest edge a preview may have, in pixels: an A4 page's long edge at 72 dpi.
_PREVIEW_LONG_EDGE = 842


def test_preview_of_a_large_bilevel_image_is_thumbnail_sized(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """Final review, Critical 1: MuPDF sizes an image's page from its DPI
    metadata, so ``get_pixmap(dpi=72)`` drew a 72 dpi image at full size. The
    preview is drawn at a zoom that fits the long edge of an A4 page, whatever
    the image declares."""
    import io

    from PIL import Image

    from tests.pdf_fakes import bilevel_png

    scan = bilevel_png(5000, 7950, mark=(400, 400, 1200, 900), dpi=72)
    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        scan,
        content_type="image/png",
        name="scan.png",
    )

    preview = client.get(f"/api/papers/{paper_id}/preview")

    assert preview.status_code == 200, preview.text
    size = Image.open(io.BytesIO(preview.content)).size
    assert max(size) <= _PREVIEW_LONG_EDGE, size
    assert abs(size[0] / size[1] - 5000 / 7950) < 0.01, size


def test_preview_of_an_a4_pdf_keeps_its_72_dpi_size(client: TestClient) -> None:
    """The bound changes nothing for an ordinary A4 PDF: it was drawn at 72 dpi
    (595 x 842), and still is."""
    import io

    import pymupdf
    from PIL import Image

    doc = pymupdf.open()
    doc.new_page(width=595, height=842).insert_text((72, 72), "Question 1")
    pdf_bytes: bytes = doc.tobytes()
    doc.close()
    paper_id = client.post(
        "/api/papers/upload", files={"scan": ("scan.pdf", pdf_bytes, "application/pdf")}
    ).json()["paperId"]

    preview = client.get(f"/api/papers/{paper_id}/preview")

    assert preview.status_code == 200, preview.text
    assert Image.open(io.BytesIO(preview.content)).size == (595, 842)


def test_preview_of_a_stored_scan_with_no_pages_is_a_422(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """A stored PDF whose page tree is empty has nothing to draw: the render
    refuses it (``RenderRefused``, ``no_pages``) and the route answers 422 with
    the render's own message, as it did when the route raised the 422 itself.
    The refusal is logged by reason, as the crop logs its refusals (final
    review R1, minor 7)."""
    from tests.pdf_fakes import empty_page_tree_pdf

    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        empty_page_tree_pdf(),
        content_type="application/pdf",
        name="empty.pdf",
    )

    with structlog.testing.capture_logs() as logs:
        preview = client.get(f"/api/papers/{paper_id}/preview")

    assert preview.status_code == 422, preview.text
    assert preview.json()["detail"] == "Stored scan has no pages"
    refused = [e for e in logs if e["event"] == "paper_preview_refused"]
    assert refused == [
        {
            "event": "paper_preview_refused",
            "log_level": "warning",
            "paper_id": str(paper_id),
            "reason": "no_pages",
        }
    ]


# ---------------------------------------------------------------------------
# The preview renders in the interactive worker (#260).
# ---------------------------------------------------------------------------


def _a4_pdf() -> bytes:
    import pymupdf

    doc = pymupdf.open()
    doc.new_page(width=595, height=842).insert_text((72, 72), "Question 1")
    pdf_bytes: bytes = doc.tobytes()
    doc.close()
    return pdf_bytes


@pytest.mark.usefixtures("sandboxed")
def test_preview_end_to_end_in_the_worker(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """The route's three outcomes, through a real child: a PDF and an image
    are drawn there, and a stored bomb is refused there with its own message
    (the ``ScanRejectedError`` crossed the pipe intact). One child serves all
    three: a refusal is an answer, not a reason to restart it."""
    import io
    import os

    from PIL import Image

    from tests.pdf_fakes import page_bomb_pdf

    def _seed(scan: bytes, content_type: str, name: str) -> uuid.UUID:
        return _seed_stored_scan(
            paper_repo,
            storage_backend,
            settings,
            teacher_user,
            scan,
            content_type=content_type,
            name=name,
        )

    pdf = client.get(f"/api/papers/{_seed(_a4_pdf(), 'application/pdf', 'scan.pdf')}/preview")
    assert pdf.status_code == 200, pdf.text
    assert pdf.headers["content-type"] == "image/png"
    assert Image.open(io.BytesIO(pdf.content)).size == (595, 842)
    child = sandbox.INTERACTIVE_WORKER.pid()
    assert child is not None
    assert child != os.getpid()

    buf = io.BytesIO()
    Image.new("RGB", (100, 140), "white").save(buf, "PNG")
    image = client.get(f"/api/papers/{_seed(buf.getvalue(), 'image/png', 'scan.png')}/preview")
    assert image.status_code == 200, image.text
    assert image.content.startswith(b"\x89PNG\r\n\x1a\n")
    assert sandbox.INTERACTIVE_WORKER.pid() == child

    bomb = page_bomb_pdf(112_000_000)
    with structlog.testing.capture_logs() as logs:
        refused = client.get(f"/api/papers/{_seed(bomb, 'application/pdf', 'bomb.pdf')}/preview")
    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == (
        "Page 1 of this PDF contains far more drawing data than a scanned page can "
        "(over 8 MB once decompressed). Re-export it as a plain scan."
    )
    (rejected,) = [e for e in logs if e["event"] == "paper_preview_rejected"]
    assert rejected["reason"] == "page_content"
    assert rejected["detail"] == refused.json()["detail"]
    assert sandbox.INTERACTIVE_WORKER.last_outcome == "rejected"
    assert sandbox.INTERACTIVE_WORKER.pid() == child


@pytest.mark.usefixtures("sandboxed")
def test_preview_answers_422_with_the_fixed_message_when_the_worker_refuses(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A render that runs out of memory in the worker is a 422 with the fixed
    message; why it failed goes to the ``paper_preview_failed`` log line."""
    monkeypatch.setattr(
        sandbox,
        "sandbox_settings",
        lambda: SandboxSettings(interactive_data_limit_bytes=64 * 1024 * 1024),
    )
    monkeypatch.setattr(teacher, "PREVIEW_TARGET", "tests.sandbox_targets.oom")
    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        _a4_pdf(),
        content_type="application/pdf",
        name="scan.pdf",
    )

    with structlog.testing.capture_logs() as logs:
        preview = client.get(f"/api/papers/{paper_id}/preview")

    assert preview.status_code == 422, preview.text
    assert preview.json()["detail"] == "Could not render this scan"
    (failed,) = [e for e in logs if e["event"] == "paper_preview_failed"]
    assert failed["reason"] == "memory"
    assert failed["paper_id"] == str(paper_id)
    assert sandbox.INTERACTIVE_WORKER.last_outcome == "memory"


@pytest.mark.usefixtures("sandboxed")
def test_preview_answers_503_when_no_worker_can_start(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No child to render in is the server's problem, not the scan's: 503,
    so the client knows to try again, and nothing is rendered in the web
    process instead."""
    monkeypatch.setattr(sandbox.INTERACTIVE_WORKER, "_spawn", lambda: False)
    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        _a4_pdf(),
        content_type="application/pdf",
        name="scan.pdf",
    )

    with structlog.testing.capture_logs() as logs:
        preview = client.get(f"/api/papers/{paper_id}/preview")

    assert preview.status_code == 503, preview.text
    assert preview.json()["detail"] == (
        "Scan rendering is temporarily unavailable. Try again in a moment."
    )
    (failed,) = [e for e in logs if e["event"] == "paper_preview_failed"]
    assert failed["reason"] == "unavailable"
    assert sandbox.INTERACTIVE_WORKER.last_outcome == "unavailable"


# ---------------------------------------------------------------------------
# The preview's failure text, caching and revalidation (#249).
# ---------------------------------------------------------------------------


class _CountingStorage(FakeStorageBackend):
    """A :class:`FakeStorageBackend` that counts its downloads."""

    def __init__(self) -> None:
        super().__init__()
        self.downloads = 0

    def download(self, bucket: str, object_path: str) -> bytes:
        self.downloads += 1
        return super().download(bucket, object_path)


def _counting_client(client: TestClient) -> _CountingStorage:
    """Point ``client``'s storage at a fresh :class:`_CountingStorage` and return it."""
    counting = _CountingStorage()
    client.app.dependency_overrides[get_storage_backend] = lambda: counting  # type: ignore[union-attr]
    return counting


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_never_echoes_renderer_text(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#249: a renderer's own exception text (a library message, a path, a
    pointer) is not the client's business. The route answers the fixed
    message, and the text goes to the ``paper_preview_failed`` log line only.
    In process, so the exception reaches the route's generic branch as raised."""
    monkeypatch.setattr(teacher, "PREVIEW_TARGET", "tests.sandbox_targets.boom")
    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        _a4_pdf(),
        content_type="application/pdf",
        name="scan.pdf",
    )

    with structlog.testing.capture_logs() as logs:
        preview = client.get(f"/api/papers/{paper_id}/preview")

    assert preview.status_code == 422, preview.text
    assert "DISTINCTIVE" not in preview.text
    assert preview.json()["detail"] == "Could not render this scan"
    (failed,) = [e for e in logs if e["event"] == "paper_preview_failed"]
    assert "DISTINCTIVE-RENDERER-TEXT" in failed["error"]
    assert failed["paper_id"] == str(paper_id)


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_is_revalidated_not_cached(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """Owner decision S2: the browser keeps the thumbnail but asks again on
    every view (``no-cache``), so every view runs the authorisation check; a
    thumbnail cached for an hour outlived a revoked view by that hour."""
    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        _a4_pdf(),
        content_type="application/pdf",
        name="scan.pdf",
    )

    preview = client.get(f"/api/papers/{paper_id}/preview")

    assert preview.status_code == 200, preview.text
    assert preview.headers["cache-control"] == "private, no-cache"
    assert re.fullmatch(r'"[0-9a-f]{32}"', preview.headers["etag"]), preview.headers


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_etag_round_trip_skips_download_and_render(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """A revalidation whose ``If-None-Match`` names the current tag is a 304
    answered from the row: the stored object is not downloaded again and
    nothing is drawn."""
    from unittest.mock import patch

    import pymupdf

    counting = _counting_client(client)
    paper_id = _seed_stored_scan(
        paper_repo,
        counting,
        settings,
        teacher_user,
        _a4_pdf(),
        content_type="application/pdf",
        name="scan.pdf",
    )
    url = f"/api/papers/{paper_id}/preview"

    first = client.get(url)
    assert first.status_code == 200, first.text
    etag = first.headers["etag"]
    assert counting.downloads == 1

    with patch.object(pymupdf.Page, "get_pixmap") as get_pixmap:
        second = client.get(url, headers={"If-None-Match": etag})
    get_pixmap.assert_not_called()
    assert second.status_code == 304, second.text
    assert second.content == b""
    assert second.headers["etag"] == etag
    assert second.headers["cache-control"] == "private, no-cache"
    assert counting.downloads == 1


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_etag_does_not_bypass_authorisation(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    settings: Settings,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """The ETag names the paper, not the viewer, so a matching tag must never
    stand in for the visibility check: another teacher who sends the owner's
    tag gets the same 404 as without it, and nothing is downloaded."""
    from unittest.mock import patch

    import pymupdf

    counting = _counting_client(client)
    paper_id = _seed_stored_scan(
        paper_repo,
        counting,
        settings,
        teacher_user,
        _a4_pdf(),
        content_type="application/pdf",
        name="scan.pdf",
    )
    url = f"/api/papers/{paper_id}/preview"
    etag = client.get(url).headers["etag"]
    assert counting.downloads == 1

    _auth_as(client, _seed_user(pg_sessionmaker, Role.teacher), Role.teacher)
    without_tag = client.get(url)
    with patch.object(pymupdf.Page, "get_pixmap") as get_pixmap:
        with_tag = client.get(url, headers={"If-None-Match": etag})
    get_pixmap.assert_not_called()

    assert with_tag.status_code == 404, with_tag.text
    assert with_tag.json() == without_tag.json() == {"detail": f"Unknown paper: {paper_id}"}
    assert "etag" not in with_tag.headers
    assert counting.downloads == 1


def test_preview_if_none_match_is_parsed_per_rfc_9110_unit() -> None:
    """``etag_matches`` is RFC 9110 13.1.2's weak comparison over a list."""
    ours = '"abc"'
    assert teacher.etag_matches(None, ours) is False
    assert teacher.etag_matches('"abc"', ours) is True
    assert teacher.etag_matches('W/"abc"', ours) is True
    assert teacher.etag_matches('"abc"', 'W/"abc"') is True
    assert teacher.etag_matches('"x", "abc"', ours) is True
    assert teacher.etag_matches('"x","abc"', ours) is True
    assert teacher.etag_matches("*", ours) is True
    assert teacher.etag_matches(" * ", ours) is True
    assert teacher.etag_matches('"ab"', ours) is False
    assert teacher.etag_matches('"abcd"', ours) is False
    assert teacher.etag_matches("abc", ours) is False
    assert teacher.etag_matches('w/"abc"', ours) is False
    assert teacher.etag_matches('"abc', ours) is False
    assert teacher.etag_matches("", ours) is False
    assert teacher.etag_matches('"x", *', ours) is False


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_if_none_match_is_parsed_per_rfc_9110(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """At the route: a weak tag and a list containing the tag revalidate; a
    list without it gets the image again."""
    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        _a4_pdf(),
        content_type="application/pdf",
        name="scan.pdf",
    )
    url = f"/api/papers/{paper_id}/preview"
    etag = client.get(url).headers["etag"]

    assert client.get(url, headers={"If-None-Match": f"W/{etag}"}).status_code == 304
    assert client.get(url, headers={"If-None-Match": f'"other", {etag}'}).status_code == 304
    other = client.get(url, headers={"If-None-Match": '"other"'})
    assert other.status_code == 200, other.text
    assert other.content.startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_joins_every_if_none_match_line(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """RFC 9110 5.3: a list header sent as two lines is one list. The tag on
    the second line revalidates as if both were on one line."""
    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        _a4_pdf(),
        content_type="application/pdf",
        name="scan.pdf",
    )
    url = f"/api/papers/{paper_id}/preview"
    etag = client.get(url).headers["etag"]

    two_lines = [("If-None-Match", '"other"'), ("If-None-Match", etag)]
    assert client.get(url, headers=two_lines).status_code == 304


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_star_never_bypasses_authorisation_or_deletion(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """``If-None-Match: *`` matches any tag, so it is the widest probe there
    is: from another teacher it is still the 404 for a paper they cannot see,
    and from the owner after a (soft) delete it is the 404 for a paper that is
    gone. The row check comes first either way."""
    from lemely.db.deletion_repo import TeacherPaperDeletionService

    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        _a4_pdf(),
        content_type="application/pdf",
        name="scan.pdf",
    )
    url = f"/api/papers/{paper_id}/preview"
    star = {"If-None-Match": "*"}
    assert client.get(url, headers=star).status_code == 304
    unknown = {"detail": f"Unknown paper: {paper_id}"}

    _auth_as(client, _seed_user(pg_sessionmaker, Role.teacher), Role.teacher)
    stranger = client.get(url, headers=star)
    assert stranger.status_code == 404, stranger.text
    assert stranger.json() == unknown

    _auth_as(client, teacher_user, Role.teacher)
    TeacherPaperDeletionService(pg_sessionmaker).delete(str(teacher_user), str(paper_id))
    deleted = client.get(url, headers=star)
    assert deleted.status_code == 404, deleted.text
    assert deleted.json() == unknown


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_refuses_a_scan_whose_page_count_cannot_be_read(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """A page count MuPDF cannot read is a scan that cannot be checked: the
    refusal ``check_pdf_content`` gives it (``uncheckable``, its own message),
    not the generic render failure, and nothing is drawn."""
    from unittest.mock import PropertyMock, patch

    import pymupdf

    from lemely.io.scan_limits import _PAGE_COUNT_UNREADABLE_MESSAGE

    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        _a4_pdf(),
        content_type="application/pdf",
        name="scan.pdf",
    )

    unreadable = PropertyMock(side_effect=RuntimeError("cannot count"))
    with (
        patch.object(pymupdf.Document, "page_count", new_callable=lambda: unreadable),
        patch.object(pymupdf.Page, "get_pixmap") as get_pixmap,
        structlog.testing.capture_logs() as logs,
    ):
        preview = client.get(f"/api/papers/{paper_id}/preview")

    get_pixmap.assert_not_called()
    assert preview.status_code == 422, preview.text
    assert preview.json()["detail"] == _PAGE_COUNT_UNREADABLE_MESSAGE
    (rejected,) = [e for e in logs if e["event"] == "paper_preview_rejected"]
    assert rejected["reason"] == "uncheckable"


@pytest.mark.usefixtures("in_process_sandbox")
def test_preview_304_is_answered_from_the_row_after_the_object_expires(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """The documented order: the row authorises the view and is the existence
    check a 304 relies on, so a revalidation is a 304 even once the stored
    object has expired; the first request without the tag gets the 404."""
    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        _a4_pdf(),
        content_type="application/pdf",
        name="scan.pdf",
    )
    url = f"/api/papers/{paper_id}/preview"
    first = client.get(url)
    assert first.status_code == 200, first.text
    etag = first.headers["etag"]

    storage_backend.delete(
        settings.storage.bucket, f"teacher/{teacher_user}/{paper_id.hex}/scan.pdf"
    )

    assert client.get(url, headers={"If-None-Match": etag}).status_code == 304
    gone = client.get(url)
    assert gone.status_code == 404, gone.text
    assert gone.json()["detail"] == f"No stored scan for paper {paper_id}"


def test_preview_etag_names_the_paper_its_object_and_the_render_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The tag changes with the paper, with its stored object, and with
    ``PREVIEW_RENDER_VERSION`` (a change to how the thumbnail is drawn), so
    a browser never keeps a thumbnail drawn the old way."""
    row = MagicMock(spec=TeacherPaperRow)
    row.id = uuid.UUID(int=1)
    row.storage_path = "teacher/t/1/scan.pdf"
    base = teacher.preview_etag(row)
    assert re.fullmatch(r'"[0-9a-f]{32}"', base)
    assert teacher.preview_etag(row) == base

    other_paper = MagicMock(spec=TeacherPaperRow)
    other_paper.id = uuid.UUID(int=2)
    other_paper.storage_path = row.storage_path
    assert teacher.preview_etag(other_paper) != base

    other_object = MagicMock(spec=TeacherPaperRow)
    other_object.id = row.id
    other_object.storage_path = "teacher/t/1/other.pdf"
    assert teacher.preview_etag(other_object) != base

    monkeypatch.setattr(teacher, "PREVIEW_RENDER_VERSION", teacher.PREVIEW_RENDER_VERSION + 1)
    assert teacher.preview_etag(row) != base


def _streamed_rgb_png(width: int, height: int) -> bytes:
    """A white RGB PNG built row by row, so the test never holds the decoded image."""
    import struct
    import zlib

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(tag + data))
        return struct.pack(">I", len(data)) + tag + data + crc

    compressor = zlib.compressobj(6)
    row = b"\x00" + b"\xff\xff\xff" * width
    idat = bytearray()
    for _ in range(height):
        idat += compressor.compress(row)
    idat += compressor.flush()
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    signature = b"\x89PNG\r\n\x1a\n"
    return signature + chunk(b"IHDR", header) + chunk(b"IDAT", bytes(idat)) + chunk(b"IEND", b"")


def test_preview_of_an_a4_600_dpi_colour_scan_renders_in_the_worker(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    teacher_user: uuid.UUID,
) -> None:
    """An admitted colour scan must preview in the interactive worker, as it did
    in process: an A4 page scanned at 600 dpi in colour (4960 x 7016, 34.8 Mpx,
    under the 40 Mpx colour ceiling) is an ordinary upload. Rendered in the
    worker since #260: MuPDF's decode failed under the starting interactive
    limit (``RLIMIT_DATA`` 192 MiB) and needs 272 MiB (Task 11's
    measurement), inside the limit set from it."""
    from lemely.io.scan_limits import MAX_DECODE_PX

    assert MAX_DECODE_PX >= 4960 * 7016
    paper_id = _seed_stored_scan(
        paper_repo,
        storage_backend,
        settings,
        teacher_user,
        _streamed_rgb_png(4960, 7016),
        content_type="image/png",
        name="scan.png",
    )

    preview = client.get(f"/api/papers/{paper_id}/preview")

    assert preview.status_code == 200, preview.text
    assert preview.headers["content-type"] == "image/png"


_PREVIEW_PEAK_RSS_CHILD = """
from lemely.io.scan_render import render_preview_png
from tests.pdf_fakes import bilevel_png


def peak_bytes() -> int:
    with open("/proc/self/status") as status:
        for line in status:
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) * 1024
    raise SystemExit("no VmHWM")


scan = bilevel_png(10_000, 15_900, mark=(400, 400, 1200, 900), dpi=72)
# A forked child inherits its parent's peak, so reset the high-water mark
# (5 = CLEAR_REFS_MM_HIWATER_RSS) before measuring.
try:
    with open("/proc/self/clear_refs", "w") as clear:
        clear.write("5")
except OSError:
    raise SystemExit(77)  # cannot reset the high-water mark here: the parent skips
before = peak_bytes()
png = render_preview_png(scan)
print(peak_bytes() - before, len(png))
"""


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc/self/status")
def test_preview_of_a_160_mpx_bilevel_scan_has_a_bounded_peak() -> None:
    """Final review, Critical 1: a ~50 KB bilevel PNG of 10000 x 15900 at
    72 dpi -- under T12's 160 Mpx bilevel ceiling, so the upload admits it --
    was previewed at full size, against a 1 GiB instance. Measured in a child
    process (``VmHWM`` growth over the peak after imports and after building
    the file): 958 MB drawn at ``dpi=72``, 183 MB at the bounded zoom -- most
    of it MuPDF's decode of the whole image at one byte a pixel (159 MB),
    which no zoom avoids. The bound, 400 MB, sits between the two. Since
    the preview decodes images with Pillow, as the marker does (final review
    R3, I1), it is 328 MB: the decode (159 MB) and its "L" copy (159 MB),
    which Pillow needs to reduce a bilevel image by anything but nearest
    neighbour."""
    import subprocess

    root = Path(__file__).resolve().parents[1]
    proc = subprocess.run(  # noqa: S603 -- our own interpreter, our own script
        [sys.executable, "-c", _PREVIEW_PEAK_RSS_CHILD],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 77:
        pytest.skip("this environment does not let a process reset its own peak RSS")
    assert proc.returncode == 0, proc.stderr
    growth, png_len = (int(v) for v in proc.stdout.split())
    assert png_len > 0
    assert growth < 400_000_000, f"preview peak grew by {growth / 1e6:.0f} MB"


def test_preview_for_unknown_paper_is_404(client: TestClient) -> None:
    """An id with no stored scan cannot produce a preview, and does not pretend to."""
    assert client.get("/api/papers/nope/preview").status_code == 404


def test_list_papers_empty(client: TestClient) -> None:
    """With no papers, the grid is empty and every tab count is zero."""
    body = client.get("/api/papers").json()
    assert body["papers"] == []
    counts = {tab["id"]: tab["count"] for tab in body["tabs"]}
    assert counts == {"all": "0", "processing": "0", "review": "0", "waiting": "0", "released": "0"}


def test_list_papers_reports_counts(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
) -> None:
    """Graded/review papers are summarised with data-backed marks and tab counts."""
    p1 = _seed_graded_paper(
        paper_repo,
        storage_backend,
        teacher_user,
        _report(needs_review=False, confidence_score=0.95, grade="A"),
    )
    p2 = _seed_graded_paper(
        paper_repo, storage_backend, teacher_user, _report(needs_review=True, grade="D")
    )

    body = client.get("/api/papers").json()
    assert len(body["papers"]) == 2
    by_id = {p["id"]: p for p in body["papers"]}
    assert by_id[p1]["kind"] == "graded"
    assert by_id[p1]["awardedMarks"] == 2
    assert by_id[p1]["maxMarks"] == 4
    assert by_id[p2]["kind"] == "review"
    assert by_id[p2]["needsReview"] is True
    assert by_id[p2]["lifecycle"] == "review"
    assert by_id[p1]["lifecycle"] == "waiting"

    counts = {tab["id"]: tab["count"] for tab in body["tabs"]}
    assert counts == {"all": "2", "processing": "0", "review": "1", "waiting": "1", "released": "0"}


def test_get_paper_detail(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
) -> None:
    """Paper detail exposes questions, weak areas, pipeline, and detected metadata."""
    pid = _seed_graded_paper(paper_repo, storage_backend, teacher_user, _report())
    body = client.get(f"/api/papers/{pid}").json()

    assert body["awardedMarks"] == 2
    assert body["maxMarks"] == 4
    assert body["needsReview"] is True
    assert body["questions"][0]["questionId"] == "5b"
    assert body["questions"][0]["markerSource"] == "ai"
    assert body["weakAreas"][0]["topic"] == "Moments"
    # Pipeline is five data-backed steps derived from question counts.
    labels = [s["label"] for s in body["pipeline"]]
    assert labels[0] == "Scan ingested"
    assert len(body["pipeline"]) == 5
    # Detected metadata is derived from the real ExamMetadata.
    detected = {f["key"]: f["value"] for f in body["metadata"]}
    assert detected["Subject code"] == "0625"
    assert detected["Paper"] == "Paper 3"


def test_get_paper_unknown_404(client: TestClient) -> None:
    """An unknown paper id yields 404."""
    assert client.get("/api/papers/nope").status_code == 404


def test_get_paper_ungraded_reports_state_without_fabricating_a_grade(
    client: TestClient, paper_repo: TeacherPaperRepository, teacher_user: uuid.UUID
) -> None:
    """An ungraded paper reports its live state, and no marks at all.

    This used to be a 409. The refusal was the right instinct — never fabricate
    a grade — applied to the wrong scope: it also withheld the pipeline, which
    is exactly the honest, non-fabricated information a console needs to show a
    run in flight. The 409 is why the Pipeline panel went blank on a mid-run
    refresh (D6.13). Marks stay ``None``; only the state is served.
    """
    pid = uuid.uuid4()
    paper_repo.create(
        paper_id=pid,
        uploaded_by=teacher_user,
        storage_path=f"teacher/{teacher_user}/{pid.hex}/scan.pdf",
        scheme_storage_path=None,
        original_filename="scan.pdf",
        content_type="application/pdf",
        byte_size=10,
    )

    body = client.get(f"/api/papers/{pid}").json()

    assert body["kind"] == "queued"
    assert body["awardedMarks"] is None
    assert body["maxMarks"] is None
    assert body["questions"] == []
    assert body["weakAreas"] == []
    # Nothing is claimed to be running: the worker has not picked it up yet.
    assert [s["state"] for s in body["pipeline"]] == ["done", "idle", "idle", "idle", "idle"]


def test_grading_queue_flags_low_confidence(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
) -> None:
    """The queue surfaces low-confidence questions, sorted ascending by confidence.

    Rows are identified by ``paperId`` rather than a student name: a console
    upload's ``student_id`` is always null today (D1.12 — it is a real FK
    column now, not an arbitrary test label), so a row is named for its
    paper, same as the grid.
    """
    p1 = _seed_graded_paper(
        paper_repo, storage_backend, teacher_user, _report(confidence_score=0.78, needs_review=True)
    )
    p2 = _seed_graded_paper(
        paper_repo, storage_backend, teacher_user, _report(confidence_score=0.61, needs_review=True)
    )
    # A high-confidence, no-review paper must NOT appear.
    _seed_graded_paper(
        paper_repo,
        storage_backend,
        teacher_user,
        _report(confidence_score=0.99, needs_review=False),
    )

    rows = client.get("/api/grading/queue").json()["rows"]
    assert [r["paperId"] for r in rows] == [p2, p1]
    assert rows[0]["confidence"] == 0.61
    assert rows[0]["questionId"] == "5b"
    assert rows[0]["topic"] == "Moments"


# ---------------------------------------------------------------------------
# Mark schemes.
# ---------------------------------------------------------------------------


def test_schemes_empty(client: TestClient, corpus_repo: SchemeCorpusRepository) -> None:
    """No stored schemes in the corpus → empty list with a zeroed "Parsed" stat.

    The old "Failed" card is gone (spec §4.3): nothing on disk can fail to
    load any more, so only "Parsed" is emitted.
    """
    body = client.get("/api/schemes").json()
    assert body["schemes"] == []
    assert [s["key"] for s in body["stats"]] == ["Parsed"]
    assert body["stats"][0]["value"] == "0"


@pytest.mark.usefixtures("sandboxed")
def test_upload_scheme_persists_row_and_pdf(
    client: TestClient,
    corpus_repo: SchemeCorpusRepository,
    storage_backend: FakeStorageBackend,
    scheme_pdf_bytes: bytes,
) -> None:
    """A real scheme upload lands as a ``mark_schemes`` row plus a stored PDF (spec §4.3).

    Pins the object key exactly: ``schemes/{mark_scheme_id}/{safe_name}``
    (spec §4.1), keyed on the server-generated scheme id, never the client
    filename alone.
    """
    resp = client.post(
        "/api/schemes",
        files={"scheme_pdf": ("0625_s23_ms_11.pdf", scheme_pdf_bytes, "application/pdf")},
    )
    assert resp.status_code == 200
    rows = corpus_repo.list_rows()
    assert len(rows) == 1 and rows[0].doc == "0625_s23_ms_11.pdf"
    keys = [k for (_b, k) in storage_backend._objects]
    assert keys == [f"schemes/{rows[0].id}/0625_s23_ms_11.pdf"]
    listing = client.get("/api/schemes").json()
    assert [s["key"] for s in listing["stats"]] == ["Parsed"]
    assert listing["stats"][0]["value"] == "1"


def test_schemes_lists_corpus_rows_with_data_backed_fields(
    client: TestClient, corpus_repo: SchemeCorpusRepository
) -> None:
    """A stored corpus row is surfaced with data-backed row fields, not on-disk JSON."""
    corpus_repo.store(_scheme(), provenance="teacher_upload:deterministic")

    body = client.get("/api/schemes").json()
    assert len(body["schemes"]) == 1
    row = body["schemes"][0]
    # `_scheme()` (this module's builder, above) is Paper 3 Variant 1, May/June 2020.
    assert row["paper"] == "Paper 3 V1"
    assert row["session"] == "May/June 2020"
    assert row["maxMarks"] == 2
    assert row["questionCount"] == 1
    assert row["status"] == "parsed"
    stats = {s["key"]: s["value"] for s in body["stats"]}
    assert stats["Parsed"] == "1"


@pytest.mark.usefixtures("in_process_sandbox")
def test_upload_unknown_subject_scheme_is_422_and_stores_nothing(
    client: TestClient,
    corpus_repo: SchemeCorpusRepository,
    storage_backend: FakeStorageBackend,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A subject with no bundled syllabus taxonomy is a 422, not a silently-lost upload.

    ``SchemeCorpusRepository.store`` returns ``None`` for this case rather
    than raising; the route must turn that into a 422 and must not upload the
    PDF to storage on that path. In process: the parser stand-in is patched
    into this process, which a worker child would never see.
    """
    from lemely.core.loose_schemas import (
        AnswerPoint,
        MarkScheme,
        MarkSchemeMetadata,
        PaperType,
        Question,
        QuestionType,
        SchemeFormat,
        SessionMonth,
    )

    bogus_scheme = MarkScheme(
        metadata=MarkSchemeMetadata(
            subject="Unknown Subject",
            subject_code="9999",
            paper_number=1,
            paper_variant=1,
            session_month=SessionMonth.MAY_JUNE,
            session_year=2024,
            paper_type=PaperType.THEORY_CORE,
            maximum_mark=2,
            scheme_format=SchemeFormat.POINT_BASED,
        ),
        questions=[
            Question(
                id="1",
                marks=2,
                type=QuestionType.RECALL,
                answer_points=[AnswerPoint(id="p1", point="correct", marks=2)],
            )
        ],
    )

    class _FakeParser:
        def __init__(self, *, cfg: object) -> None: ...

        def __call__(self, pdf_path: object) -> MarkScheme:
            return bogus_scheme

    monkeypatch.setattr("lemely.io.det.DeterministicMarkSchemeParser", _FakeParser)

    resp = client.post(
        "/api/schemes",
        files={"scheme_pdf": ("nine.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert resp.status_code == 422
    assert corpus_repo.list_rows() == []
    assert storage_backend._objects == {}


def _patch_parser_to_return(monkeypatch: pytest.MonkeyPatch, scheme: MarkScheme) -> None:
    """Make ``parse_scheme_pdf``'s lazy ``DeterministicMarkSchemeParser`` import return ``scheme``.

    Isolates the re-upload tests below from the real parser (and the real
    filename-derived paper identity it would extract), so "the same paper" is
    guaranteed by construction rather than by picking real PDF bytes/filenames
    that happen to parse identically. Only in process (``in_process_sandbox``):
    the parse runs in a worker child otherwise, which never sees the patch.
    """

    class _FakeParser:
        def __init__(self, *, cfg: object) -> None: ...

        def __call__(self, pdf_path: object) -> MarkScheme:
            return scheme

    monkeypatch.setattr("lemely.io.det.DeterministicMarkSchemeParser", _FakeParser)


@pytest.mark.usefixtures("in_process_sandbox")
def test_reupload_same_filename_replaces_the_stored_pdf_without_error(
    client: TestClient,
    corpus_repo: SchemeCorpusRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Re-uploading a scheme for an already-corpus'd paper reuses its scheme_id.

    ``store`` is insert-or-replace, keyed on paper identity (not on upload),
    so a second upload of the *same* paper — same client filename this time —
    produces the identical object key as the first. A create-only backend
    (real GCS, and the faithful fake) refuses to overwrite that key in place;
    the route must delete the stale object before writing the new one, or the
    second upload fails even though nothing about the request is wrong.
    """
    _patch_parser_to_return(monkeypatch, _scheme())

    first = client.post(
        "/api/schemes",
        files={"scheme_pdf": ("same.pdf", b"%PDF-1.4 v1", "application/pdf")},
    )
    assert first.status_code == 200
    second = client.post(
        "/api/schemes",
        files={"scheme_pdf": ("same.pdf", b"%PDF-1.4 v2", "application/pdf")},
    )
    assert second.status_code == 200

    rows = corpus_repo.list_rows()
    assert len(rows) == 1  # insert-or-replace: one paper, one row, not two.
    key = (settings.storage.bucket, f"schemes/{rows[0].id}/same.pdf")
    assert list(storage_backend._objects) == [key]
    assert storage_backend._objects[key] == b"%PDF-1.4 v2"


@pytest.mark.usefixtures("in_process_sandbox")
def test_reupload_different_filename_does_not_orphan_the_old_pdf(
    client: TestClient,
    corpus_repo: SchemeCorpusRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A corrected re-upload under a new filename must not leave the old object behind.

    Same scheme_id as the previous test (insert-or-replace on paper identity)
    but a *different* client filename this time, so the new object key
    differs from the old one — the create-only collision from the sibling
    test above does not fire here, but without an explicit delete the old
    key is a permanent orphan: nothing else in the app ever points at it or
    cleans it up.
    """
    _patch_parser_to_return(monkeypatch, _scheme())

    first = client.post(
        "/api/schemes",
        files={"scheme_pdf": ("original.pdf", b"%PDF-1.4 v1", "application/pdf")},
    )
    assert first.status_code == 200
    second = client.post(
        "/api/schemes",
        files={"scheme_pdf": ("corrected.pdf", b"%PDF-1.4 v2", "application/pdf")},
    )
    assert second.status_code == 200

    rows = corpus_repo.list_rows()
    assert len(rows) == 1
    old_key = (settings.storage.bucket, f"schemes/{rows[0].id}/original.pdf")
    new_key = (settings.storage.bucket, f"schemes/{rows[0].id}/corrected.pdf")
    assert old_key not in storage_backend._objects, "the old PDF was orphaned, not cleaned up"
    assert list(storage_backend._objects) == [new_key]
    assert storage_backend._objects[new_key] == b"%PDF-1.4 v2"


# ---------------------------------------------------------------------------
# The scheme parse runs in the extraction worker (#260, final review R3, I3).
# ---------------------------------------------------------------------------

#: A CAIE-style name, so the parser reads the paper's identity from it.
_SCHEME_NAME = "0625_s23_ms_41.pdf"
_MB = 1024 * 1024


@pytest.fixture
def _forget_last_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear the extraction worker's ``last_outcome``, which outlives a worker
    shutdown, so an assertion on it reads this test's call and no earlier one."""
    monkeypatch.setattr(sandbox.EXTRACTION_WORKER, "last_outcome", None)


def _post_scheme(client: TestClient, data: bytes, name: str = _SCHEME_NAME) -> Response:
    return client.post("/api/schemes", files={"scheme_pdf": (name, data, "application/pdf")})


@pytest.mark.usefixtures("sandboxed", "_forget_last_outcome")
def test_upload_scheme_parses_a_synthetic_scheme_in_the_worker(
    client: TestClient,
    corpus_repo: SchemeCorpusRepository,
    storage_backend: FakeStorageBackend,
    settings: Settings,
) -> None:
    """A valid scheme still parses and files through the route, and the parse
    ran in the extraction worker's child, not in the web process."""
    resp = _post_scheme(client, synthetic_theory_scheme_pdf(questions=4, parts=3))

    assert resp.status_code == 200, resp.text
    assert sandbox.EXTRACTION_WORKER.last_outcome == "ok"
    assert sandbox.EXTRACTION_WORKER.pid() is not None
    (row,) = corpus_repo.list_rows()
    assert (row.doc, row.maximum_mark, row.question_count) == (_SCHEME_NAME, 24, 4)
    assert (resp.json()["maxMarks"], resp.json()["paper"]) == (24, "Paper 4 V1")
    assert list(storage_backend._objects) == [
        (settings.storage.bucket, f"schemes/{row.id}/{_SCHEME_NAME}")
    ]


@pytest.mark.usefixtures("sandboxed", "_forget_last_outcome")
def test_upload_scheme_parse_failure_is_a_422_with_only_the_fixed_text(
    client: TestClient,
    corpus_repo: SchemeCorpusRepository,
    storage_backend: FakeStorageBackend,
) -> None:
    """The parser's refusal crosses the worker as a ``ParseError``; the client
    gets the fixed text, and the parser's own message (which names the file)
    goes to the ``scheme_parse_failed`` log line only."""
    with structlog.testing.capture_logs() as logs:
        resp = _post_scheme(client, synthetic_theory_scheme_pdf(maximum_mark_on_cover=False))

    assert resp.status_code == 422
    assert resp.json() == {"detail": "Could not read this mark scheme"}
    assert "maximum_mark" not in resp.text
    assert _SCHEME_NAME not in resp.text
    (failed,) = [e for e in logs if e["event"] == "scheme_parse_failed"]
    assert (failed["reason"], failed["error_type"]) == ("parse", "ParseError")
    assert "Cannot extract maximum_mark" in failed["error"]
    assert sandbox.EXTRACTION_WORKER.last_outcome == "rejected"
    assert corpus_repo.list_rows() == []
    assert storage_backend._objects == {}


@pytest.mark.parametrize(
    ("target", "reason"),
    [("tests.sandbox_targets.boom", "error"), ("tests.sandbox_targets.oom", "memory")],
)
@pytest.mark.usefixtures("sandboxed", "_forget_last_outcome")
def test_upload_scheme_worker_failure_is_a_422_with_only_the_fixed_text(
    client: TestClient,
    corpus_repo: SchemeCorpusRepository,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
    reason: str,
) -> None:
    """An exception the parse raises (a ``SandboxError``) or a parse that runs
    the child out of memory (``SandboxMemory``) is the same 422 with the
    fixed text; the failure's own text stays in the log."""
    monkeypatch.setattr(
        sandbox,
        "sandbox_settings",
        lambda: SandboxSettings(extraction_data_limit_bytes=128 * _MB),
    )
    monkeypatch.setattr(scheme_parse, "SCHEME_PARSE_TARGET", target)

    with structlog.testing.capture_logs() as logs:
        resp = _post_scheme(client, synthetic_theory_scheme_pdf())

    assert resp.status_code == 422
    assert resp.json() == {"detail": "Could not read this mark scheme"}
    assert "DISTINCTIVE-RENDERER-TEXT" not in resp.text
    assert "worker" not in resp.text
    (failed,) = [e for e in logs if e["event"] == "scheme_parse_failed"]
    assert failed["reason"] == reason
    assert sandbox.EXTRACTION_WORKER.last_outcome == reason
    assert corpus_repo.list_rows() == []


@pytest.mark.usefixtures("sandboxed", "_forget_last_outcome")
def test_upload_scheme_parse_is_cut_at_the_scheme_timeout(
    client: TestClient,
    corpus_repo: SchemeCorpusRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``POST /api/schemes`` cuts a slow parse at ``scheme_parse_timeout_seconds``
    (not ``upload_check_timeout_seconds``, nor the extraction timeout): a 422
    with the fixed text, and the cause only in the log."""
    monkeypatch.setattr(
        sandbox,
        "sandbox_settings",
        lambda: SandboxSettings(
            enabled=True,
            scheme_parse_timeout_seconds=0.5,
            extraction_timeout_seconds=180,
            upload_check_timeout_seconds=180,
        ),
    )
    monkeypatch.setattr(
        scheme_parse, "SCHEME_PARSE_TARGET", "tests.sandbox_targets.slow_scheme_parse"
    )

    started = time.monotonic()
    with structlog.testing.capture_logs() as logs:
        resp = _post_scheme(client, synthetic_theory_scheme_pdf())

    assert time.monotonic() - started < 2.5, "the parse ran to its own end"
    assert resp.status_code == 422, resp.text
    assert resp.json() == {"detail": "Could not read this mark scheme"}
    (failed,) = [e for e in logs if e["event"] == "scheme_parse_failed"]
    assert failed["reason"] == "timeout"
    assert corpus_repo.list_rows() == []


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="VmHWM is Linux-only")
@pytest.mark.usefixtures("sandboxed", "_forget_last_outcome")
def test_upload_scheme_bomb_is_refused_without_growing_the_web_process(
    client: TestClient, corpus_repo: SchemeCorpusRepository
) -> None:
    """The reviewer's pdfplumber bomb at 1 GiB: a 1 MB PDF whose one page
    inflates to 1 GiB of spaces. Parsed in the web process it needs about
    2.1 GiB (the 200 MiB one took it 416 MiB); in the worker the child runs
    out under its limit, the upload is a 422 with the fixed text, and the
    test process's peak barely moves. The next upload gets a working child."""
    bomb = whitespace_bomb_pdf(1024 * _MB)
    assert len(bomb) < 2 * _MB
    # Control: the route works, and the child, the app and the multipart
    # parser are all warm before the peak is reset.
    assert _post_scheme(client, synthetic_theory_scheme_pdf()).status_code == 200
    before = reset_peak_rss()

    with structlog.testing.capture_logs() as logs:
        resp = _post_scheme(client, bomb, name="0625_s23_ms_42.pdf")
    grown = peak_rss_bytes() - before

    assert resp.status_code == 422, resp.text
    assert grown < 32 * _MB, f"the test process grew by {grown / _MB:.0f} MiB"
    assert resp.json() == {"detail": "Could not read this mark scheme"}
    # Measured: pdfminer catches the MemoryError and raises its own
    # exception, so the child reports an error (SandboxError), not memory.
    assert sandbox.EXTRACTION_WORKER.last_outcome in {"error", "memory"}
    (failed,) = [e for e in logs if e["event"] == "scheme_parse_failed"]
    assert "MemoryError" in failed["error"]
    assert [r.doc for r in corpus_repo.list_rows()] == [_SCHEME_NAME]
    again = _post_scheme(client, synthetic_theory_scheme_pdf(), name="0625_s23_ms_43.pdf")
    assert again.status_code == 200, again.text


@pytest.mark.usefixtures("sandboxed")
def test_upload_scheme_behind_a_running_extraction_is_a_503_within_its_timeout(
    client: TestClient,
    corpus_repo: SchemeCorpusRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scheme parse shares the extraction worker. An extraction stream
    holding it makes the parse wait out ``scheme_parse_timeout_seconds``,
    then answer 503 so the client tries again; the extraction is not
    disturbed."""
    worker = sandbox.EXTRACTION_WORKER
    primed = threading.Event()
    extracted: list[int] = []
    failures: list[BaseException] = []

    def extract() -> None:
        stream = worker.stream(
            "tests.sandbox_targets.slow_count", 3, 1.0, timeout=30, item_type=int
        )
        try:
            with contextlib.closing(stream):
                extracted.append(next(stream))
                primed.set()
                extracted.extend(stream)
        except BaseException as exc:  # reported on the main thread
            failures.append(exc)
            primed.set()

    extraction = threading.Thread(target=extract)
    extraction.start()
    try:
        assert primed.wait(timeout=60), "the extraction stream never yielded"
        assert not failures, failures
        monkeypatch.setattr(
            sandbox,
            "sandbox_settings",
            lambda: SandboxSettings(enabled=True, scheme_parse_timeout_seconds=0.5),
        )
        with structlog.testing.capture_logs() as logs:
            resp = _post_scheme(client, synthetic_theory_scheme_pdf())
    finally:
        extraction.join(timeout=30)
    assert not extraction.is_alive()
    assert resp.status_code == 503, resp.text
    assert resp.json() == {
        "detail": "Reading mark schemes is temporarily unavailable. Try again in a moment."
    }
    assert [(e["event"], e["reason"]) for e in logs if e["event"] == "scheme_parse_failed"] == [
        ("scheme_parse_failed", "unavailable")
    ]
    assert not failures, failures
    assert extracted == [0, 1, 2]
    assert corpus_repo.list_rows() == []


@pytest.mark.usefixtures("sandboxed", "_forget_last_outcome")
def test_upload_scheme_is_a_503_when_no_worker_can_start(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No child to parse in is the server's problem: 503, and nothing is
    parsed in the web process instead."""
    monkeypatch.setattr(sandbox.EXTRACTION_WORKER, "_spawn", lambda: False)

    resp = _post_scheme(client, synthetic_theory_scheme_pdf())

    assert resp.status_code == 503, resp.text
    assert sandbox.EXTRACTION_WORKER.last_outcome == "unavailable"


def test_upload_scheme_parses_off_the_event_loop(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``upload_scheme`` is ``async def``: the blocking worker call must run on
    a thread, or every other request in the process waits for the parse."""
    import asyncio

    calls: list[bool] = []

    def fake_parse(data: bytes, filename: str, cfg: object, *, timeout: float) -> MarkScheme:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            calls.append(False)
        else:
            calls.append(True)
        return _scheme()

    monkeypatch.setattr(teacher, "parse_scheme_in_worker", fake_parse)

    assert _post_scheme(client, b"%PDF-1.4 stand-in").status_code == 200
    assert calls == [False], "the parse ran on the event loop's thread"


# ---------------------------------------------------------------------------
# AI quizzes.
# ---------------------------------------------------------------------------


def test_quiz_pools_counts_from_bank(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    bank_service: QuestionBankService,
) -> None:
    """Pool counts reflect the bank (past/mine/ai), not the on-disk scan.

    D3.6 §2: ``/quizzes/pools`` moved off ``output_dir/questions`` onto
    :class:`QuestionBankService` (chunk D). ``mine`` counts this teacher's
    own ``teacher_upload`` rows; ``ai`` counts visible ``generated`` rows
    (platform-shared here); ``past`` counts visible ``past_paper`` rows.
    """
    _use_class_service(client, class_service)
    _use_bank_service(client, bank_service)
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    _auth_as(client, teacher, Role.teacher)

    _seed_bank_row(pg_sessionmaker, subject_code="0625", source=QuestionSource.past_paper)
    _seed_bank_row(
        pg_sessionmaker,
        subject_code="0625",
        source=QuestionSource.teacher_upload,
        owner_id=teacher,
    )
    _seed_bank_row(pg_sessionmaker, subject_code="0625", source=QuestionSource.generated)

    pools = {
        p["key"]: p for p in client.get("/api/quizzes/pools?subject_code=0625").json()["pools"]
    }
    assert pools["past"]["count"] == 1
    assert pools["mine"]["count"] == 1
    assert pools["ai"]["count"] == 1


def test_quiz_pools_past_paper_honest_zero_message(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    bank_service: QuestionBankService,
) -> None:
    """A subject with no indexed past-paper rows says so in D3.7's exact words."""
    _use_class_service(client, class_service)
    _use_bank_service(client, bank_service)
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    _auth_as(client, teacher, Role.teacher)

    pools = {
        p["key"]: p
        for p in client.get("/api/quizzes/pools?subject_code=0625-empty").json()["pools"]
    }
    assert pools["past"]["count"] == 0
    assert "no past-paper questions indexed for 0625-empty" in pools["past"]["detail"].lower()
    assert "use generated questions" in pools["past"]["detail"].lower()


def test_quiz_pools_two_teacher_isolation(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    bank_service: QuestionBankService,
) -> None:
    """Teacher A must never see teacher B's uploaded questions in ``mine`` (D3.6 §2).

    The pre-chunk-D behaviour scanned a process-global disk directory, so
    every teacher saw every other teacher's generated/uploaded questions —
    the leak this chunk closes. Pinned here with two real teachers.
    """
    _use_class_service(client, class_service)
    _use_bank_service(client, bank_service)
    teacher_a = _seed_user(pg_sessionmaker, Role.teacher)
    teacher_b = _seed_user(pg_sessionmaker, Role.teacher)
    _seed_bank_row(
        pg_sessionmaker,
        subject_code="0625-iso",
        source=QuestionSource.teacher_upload,
        owner_id=teacher_b,
    )

    _auth_as(client, teacher_a, Role.teacher)
    pools_a = {
        p["key"]: p for p in client.get("/api/quizzes/pools?subject_code=0625-iso").json()["pools"]
    }
    assert pools_a["mine"]["count"] == 0

    _auth_as(client, teacher_b, Role.teacher)
    pools_b = {
        p["key"]: p for p in client.get("/api/quizzes/pools?subject_code=0625-iso").json()["pools"]
    }
    assert pools_b["mine"]["count"] == 1


def test_quiz_topics_from_history(client: TestClient, history_store: HistoryStore) -> None:
    """Quiz topics are derived from aggregate history weaknesses; none pre-selected."""
    _seed_history_record(
        history_store, "amelia", percentage=60.0, grade="C", topic="Thermal physics"
    )
    topics = client.get("/api/quizzes/topics").json()["topics"]
    assert topics
    assert topics[0]["topic"] == "Thermal physics"
    assert topics[0]["marksLost"] == 10
    assert all(t["selected"] is False for t in topics)


def test_quiz_preview_selects_existing_without_gemini(
    client: TestClient,
    gemini_client: MagicMock,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    bank_service: QuestionBankService,
) -> None:
    """Preview reuses bank questions and never calls Gemini when count is met.

    The reuse pool moved off ``output_dir/questions`` onto the bank in chunk
    D: nothing writes that directory any more, so a disk-seeded pool would
    make this test assert a path that can no longer fire in production.
    """
    _use_class_service(client, class_service)
    _use_bank_service(client, bank_service)
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    _auth_as(client, teacher, Role.teacher)

    _seed_bank_row(
        pg_sessionmaker,
        subject_code="0625",
        source=QuestionSource.generated,
        owner_id=teacher,
        prompt="Existing Q",
        source_question_ids=["src1"],
    )

    body = client.post("/api/quizzes/preview?subject_code=0625&count=1").json()
    assert body["subjectCode"] == "0625"
    assert len(body["questions"]) == 1
    assert body["questions"][0]["source"] == "existing"
    assert body["questions"][0]["prompt"] == "Existing Q"
    gemini_client.generate_structured.assert_not_called()


def test_quiz_preview_reuse_pool_is_scoped_to_the_calling_teacher(
    client: TestClient,
    gemini_client: MagicMock,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    bank_service: QuestionBankService,
) -> None:
    """One teacher's generated questions never reach another's preview.

    The old ``output_dir/questions`` scan was process-global — every
    teacher's generated questions fed every other teacher's quiz. Reading
    the bank behind ``visible_bank_filter`` closes that in the
    preview/generate path, not just in ``/quizzes/pools``.
    """
    _use_class_service(client, class_service)
    _use_bank_service(client, bank_service)
    owner = _seed_user(pg_sessionmaker, Role.teacher)
    intruder = _seed_user(pg_sessionmaker, Role.teacher)
    _seed_bank_row(
        pg_sessionmaker,
        subject_code="0625",
        source=QuestionSource.generated,
        owner_id=owner,
        prompt="Owner's private Q",
        source_question_ids=["src1"],
    )

    _auth_as(client, intruder, Role.teacher)
    body = client.post("/api/quizzes/preview?subject_code=0625&count=1").json()
    prompts = [q["prompt"] for q in body["questions"]]
    assert "Owner's private Q" not in prompts

    _auth_as(client, owner, Role.teacher)
    body = client.post("/api/quizzes/preview?subject_code=0625&count=1").json()
    assert [q["prompt"] for q in body["questions"]] == ["Owner's private Q"]
    gemini_client.generate_structured.assert_not_called()


def test_quiz_preview_without_key_returns_pool_not_500(
    client: TestClient,
    gemini_client: MagicMock,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    bank_service: QuestionBankService,
) -> None:
    """With no API key and a shortfall, preview returns pool questions, never 500.

    Regression for the Gemini-absent HIGH item: the default no-key state must not
    attempt generation (which would raise → 500). The one existing question is
    still returned; the AI top-up is silently skipped.
    """
    _use_class_service(client, class_service)
    _use_bank_service(client, bank_service)
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    _auth_as(client, teacher, Role.teacher)

    _seed_bank_row(
        pg_sessionmaker,
        subject_code="0625",
        source=QuestionSource.generated,
        owner_id=teacher,
        prompt="Existing Q",
        source_question_ids=["src1"],
    )

    # count=5 > 1 existing → a shortfall that would normally trigger generation.
    resp = client.post("/api/quizzes/preview?subject_code=0625&count=5")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["questions"]) == 1
    assert body["questions"][0]["source"] == "existing"
    gemini_client.generate_structured.assert_not_called()


def test_quiz_generate_without_key_returns_pool_not_500(
    client: TestClient,
    gemini_client: MagicMock,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    bank_service: QuestionBankService,
) -> None:
    """generate with no key + shortfall returns pool questions (non-500).

    Also asserts the D3.6/D3.7 write-side change: the resulting question(s)
    are now persisted to the question bank (``source=generated``,
    ``difficulty_source=declared_by_generator``, ``owner_id=`` the calling
    teacher) instead of a JSON file — chunk D moved this write off disk.
    """
    _use_class_service(client, class_service)
    _use_bank_service(client, bank_service)
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    _auth_as(client, teacher, Role.teacher)

    _seed_bank_row(
        pg_sessionmaker,
        subject_code="0625",
        source=QuestionSource.generated,
        owner_id=teacher,
        prompt="Existing Q",
        source_question_ids=["src1"],
    )

    resp = client.post("/api/quizzes/generate?subject_code=0625&count=5")
    assert resp.status_code == 200
    assert len(resp.json()["questions"]) == 1
    gemini_client.generate_structured.assert_not_called()

    # Still exactly one row: the reused question is not written back into the
    # bank it was read from. An unfiltered write-back would inflate the live
    # pool count on every generate.
    with pg_sessionmaker() as session:
        rows = session.scalars(
            select(QuestionBank).where(QuestionBank.subject_code == "0625")
        ).all()
    assert len(rows) == 1
    assert rows[0].source == QuestionSource.generated
    assert rows[0].difficulty_source == DifficultySource.declared_by_generator
    assert rows[0].owner_id == teacher
    assert rows[0].prompt == "Existing Q"


def test_quiz_generate_repeated_does_not_duplicate_reused_bank_rows(
    client: TestClient,
    gemini_client: MagicMock,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    bank_service: QuestionBankService,
) -> None:
    """Generating twice must not grow the bank by re-inserting reused questions.

    Since the reuse pool now reads the bank, a naive "persist every question
    in the built quiz" would re-insert what it just read, doubling the pool
    on each call. Generated rows carry no ``paper_id``, so the partial
    unique index that makes the past-paper ingest idempotent does not cover
    them — this has to be enforced in the write path.
    """
    _use_class_service(client, class_service)
    _use_bank_service(client, bank_service)
    teacher = _seed_user(pg_sessionmaker, Role.teacher)
    _auth_as(client, teacher, Role.teacher)

    _seed_bank_row(
        pg_sessionmaker,
        subject_code="0625",
        source=QuestionSource.generated,
        owner_id=teacher,
        prompt="Existing Q",
        source_question_ids=["src1"],
    )

    def _bank_count() -> int:
        with pg_sessionmaker() as session:
            return len(
                session.scalars(
                    select(QuestionBank).where(QuestionBank.subject_code == "0625")
                ).all()
            )

    for _ in range(3):
        assert client.post("/api/quizzes/generate?subject_code=0625&count=5").status_code == 200
        assert _bank_count() == 1
    gemini_client.generate_structured.assert_not_called()


# ---------------------------------------------------------------------------
# Classes.
#
# P3.1/D3.1 replaced the implicit ``"all"`` cohort these two endpoints used to
# serve (every student with *any* history, treated as one fake class) with the
# real DB-backed class model. The three tests that lived here
# (``test_classes_empty``, ``test_classes_summary_from_history``,
# ``test_class_detail_distribution_and_roster``) asserted exactly that
# implicit behaviour — an empty store meaning "no classes" and *every* student
# with history appearing in a single synthetic "All students" class — which is
# now the cross-tenant leak D1.6 flagged as the outstanding gap. That
# behaviour no longer exists (a class is only ever the teacher's *real*,
# explicitly-enrolled roster), so those three assertions are obsolete rather
# than something to rewrite in place; they are superseded by:
#   * tests/test_class_repo.py — ClassService ownership/roster/enrolment
#     logic against real Postgres.
#   * tests/test_web_classes.py — the same GET /api/teacher/classes and
#     GET /api/classes/{id} HTTP paths this file used to cover, now exercised
#     against a real teacher-owned class with a real enrolled roster,
#     including the regression that matters most here: a student with history
#     but NOT enrolled in the class must not appear in it.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Overview (P3.3: scoped to the caller's own classes, real display names —
# fixes the cross-tenant leak where this route called
# ``history_store.list_students()`` for *every* student in the store and named
# at-risk rows from the raw ``history.student_id`` uuid).
# ---------------------------------------------------------------------------


def _join_student(
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    join_code: str,
    display_name: str,
) -> uuid.UUID:
    """Seed a student user and enrol them into a class via its join code."""
    student = _seed_user(pg_sessionmaker, Role.student, display_name=display_name)
    class_service.join_by_code(student, join_code)
    return student


def test_overview_empty_for_teacher_with_no_classes(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], class_service: ClassService
) -> None:
    """A teacher with no classes gets a coherent empty overview, never a 500."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)

    body = client.get("/api/teacher/overview").json()
    assert body["atRisk"] == []
    assert body["retention"] == []  # structurally-empty: no backend source
    stats = {s["key"]: s["value"] for s in body["stats"]}
    assert stats["Papers graded"] == "0"
    assert stats["At risk"] == "0"


def test_overview_group_mean_rounds_half_up(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """A mean of exactly 74.5 shows as 75 (half up, like the web), never 74 (banker's)."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    ziad = _join_student(pg_sessionmaker, class_service, cls.join_code, "Ziad")
    amelia = _join_student(pg_sessionmaker, class_service, cls.join_code, "Amelia")
    _seed_history_record(history_store, str(ziad), percentage=58.0, grade="D")
    _seed_history_record(history_store, str(amelia), percentage=91.0, grade="A")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    stats = {s["key"]: s["value"] for s in client.get("/api/teacher/overview").json()["stats"]}
    assert stats["Group mean"] == "75"


def test_overview_flags_at_risk(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """A student on a declining trend (D3.3 rule 1) appears in at-risk; a stable one does not."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    ziad = _join_student(pg_sessionmaker, class_service, cls.join_code, "Ziad")
    amelia = _join_student(pg_sessionmaker, class_service, cls.join_code, "Amelia")
    _seed_history_record(history_store, str(ziad), percentage=72.0, grade="B")
    _seed_history_record(history_store, str(ziad), percentage=65.0, grade="C")
    _seed_history_record(history_store, str(ziad), percentage=58.0, grade="D")
    _seed_history_record(history_store, str(amelia), percentage=90.0, grade="A")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    body = client.get("/api/teacher/overview").json()
    at_risk_names = {s["name"] for s in body["atRisk"]}
    # The real display name, never the raw uuid history key (the P3.3 fix).
    assert at_risk_names == {"Ziad"}
    assert "Amelia" not in at_risk_names
    stats = {s["key"]: s["value"] for s in body["stats"]}
    assert stats["Papers graded"] == "4"
    assert stats["Group mean"] == "74"  # round((58 + 90) / 2), latest paper per student
    assert body["retention"] == []


def test_overview_at_risk_carries_reason_and_evidence(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """The at-risk DTO surfaces the D3.3 reason label and structured evidence, not a bare badge."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    ziad = _join_student(pg_sessionmaker, class_service, cls.join_code, "Ziad")
    _seed_history_record(history_store, str(ziad), percentage=72.0, grade="B")
    _seed_history_record(history_store, str(ziad), percentage=65.0, grade="C")
    _seed_history_record(history_store, str(ziad), percentage=58.0, grade="D")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    body = client.get("/api/teacher/overview").json()
    ziad_row = next(s for s in body["atRisk"] if s["name"] == "Ziad")
    assert len(ziad_row["flags"]) == 1
    flag = ziad_row["flags"][0]
    assert flag["reason"] == "declining_trend"
    assert flag["summary"]  # human-readable, not an unexplained badge (spec 1.4)
    assert flag["evidence"]["percentages"] == [72.0, 65.0, 58.0]


def test_overview_flags_inactive_student(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """A student inactive >=14 days (D3.3 rule 3) is flagged even with a strong last grade."""
    from datetime import UTC, datetime, timedelta

    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    priya = _join_student(pg_sessionmaker, class_service, cls.join_code, "Priya")
    stale = (datetime.now(UTC) - timedelta(days=20)).isoformat()
    _seed_history_record(history_store, str(priya), percentage=95.0, grade="A*", recorded_at=stale)

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    body = client.get("/api/teacher/overview").json()
    priya_row = next(s for s in body["atRisk"] if s["name"] == "Priya")
    assert priya_row["flags"][0]["reason"] == "inactive"
    assert priya_row["flags"][0]["evidence"]["daysInactive"] >= 20


def test_overview_scopes_to_each_teachers_own_classes(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """Two teachers with disjoint classes each see only their own students.

    This is the precise regression P3.3 fixes: the route used to call
    ``history_store.list_students()`` — every student in the store, regardless
    of who owns them — so teacher A would have seen teacher B's students (and
    their at-risk rows) too.
    """
    teacher_a = _seed_user(pg_sessionmaker, Role.teacher)
    teacher_b = _seed_user(pg_sessionmaker, Role.teacher)
    class_a = class_service.create_class(teacher_a, "A's class")
    class_b = class_service.create_class(teacher_b, "B's class")
    assert class_a.join_code is not None
    assert class_b.join_code is not None

    student_a = _join_student(pg_sessionmaker, class_service, class_a.join_code, "Student A")
    student_b = _join_student(pg_sessionmaker, class_service, class_b.join_code, "Student B")
    # Student A is declining (at-risk); student B is not.
    _seed_history_record(history_store, str(student_a), percentage=72.0, grade="B")
    _seed_history_record(history_store, str(student_a), percentage=65.0, grade="C")
    _seed_history_record(history_store, str(student_a), percentage=58.0, grade="D")
    _seed_history_record(history_store, str(student_b), percentage=90.0, grade="A")

    _use_class_service(client, class_service)

    _auth_as(client, teacher_a, Role.teacher)
    body_a = client.get("/api/teacher/overview").json()
    stats_a = {s["key"]: s["value"] for s in body_a["stats"]}
    assert stats_a["Papers graded"] == "3"
    assert {s["name"] for s in body_a["atRisk"]} == {"Student A"}

    _auth_as(client, teacher_b, Role.teacher)
    body_b = client.get("/api/teacher/overview").json()
    stats_b = {s["key"]: s["value"] for s in body_b["stats"]}
    assert stats_b["Papers graded"] == "1"
    assert body_b["atRisk"] == []


def test_overview_malformed_caller_id_is_401(
    client: TestClient, class_service: ClassService
) -> None:
    """A token whose ``sub`` is not a UUID must not reach the DB as a 500."""
    _use_class_service(client, class_service)
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id="not-a-uuid", role=Role.teacher.value
    )
    # The team guard rejects a non-UUID token subject before the handler runs.
    assert client.get("/api/teacher/overview").status_code == 401


# ---------------------------------------------------------------------------
# Recent activity — T-01 item 4 (P3.7 chunk a, D3.12).
# ---------------------------------------------------------------------------

_STUDENT_ID = "3f6c1b0e-6f5e-4b0a-9f3e-2c1d0a7b8e91"


def test_overview_recent_activity_spans_papers_and_quizzes(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """``recentActivity`` includes both a past paper and a quiz, newest first."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    ziad = _join_student(pg_sessionmaker, class_service, cls.join_code, "Ziad")
    _seed_history_record(
        history_store,
        str(ziad),
        percentage=80.0,
        grade="B",
        recorded_at="2026-08-01T10:00:00+00:00",
    )
    _seed_history_record(
        history_store,
        str(ziad),
        percentage=40.0,
        grade="",
        origin="quiz",
        recorded_at="2026-08-02T10:00:00+00:00",
    )

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    body = client.get("/api/teacher/overview").json()
    activity = body["recentActivity"]
    assert len(activity) == 2
    # Newest first: the quiz (Aug 2) before the paper (Aug 1).
    assert activity[0]["origin"] == "quiz"
    assert activity[0]["studentName"] == "Ziad"
    assert activity[0]["studentId"] == str(ziad)
    assert activity[0]["percentage"] == 40.0
    assert activity[1]["origin"] == "past_paper"
    assert activity[1]["grade"] == "B"


def test_overview_recent_activity_quiz_grade_is_null_not_last_paper_grade() -> None:
    """A quiz's ``grade`` must be ``None``, never the student's last *paper* grade.

    This is the exact mistake D3.9 exists to prevent: a quiz has no grade,
    and substituting the student's most recent paper grade would misattribute
    someone else's evidence (a different assessment, a different date) to
    this submission.
    """
    from lemely.web.routers.teacher import _recent_activity

    history = StudentHistory(
        student_id=_STUDENT_ID,
        records=[
            PaperRecord(
                student_id=_STUDENT_ID,
                metadata=_metadata(),
                awarded_marks=64,
                maximum_marks=80,
                percentage=80.0,
                grade="B",
                weak_areas=[],
                recorded_at="2026-08-01T10:00:00+00:00",
                origin="past_paper",
            ),
            PaperRecord(
                student_id=_STUDENT_ID,
                metadata=_metadata(),
                awarded_marks=4,
                maximum_marks=10,
                percentage=40.0,
                grade="",
                weak_areas=[],
                recorded_at="2026-08-02T10:00:00+00:00",
                origin="quiz",
            ),
        ],
    )

    activity = _recent_activity([(history, "Ziad")])

    assert len(activity) == 2
    quiz_entry = next(a for a in activity if a.origin == "quiz")
    assert quiz_entry.grade is None
    paper_entry = next(a for a in activity if a.origin == "past_paper")
    assert paper_entry.grade == "B"


def test_overview_recent_activity_is_capped_and_sorted_newest_first() -> None:
    """More than the cap: only the ``limit`` newest records survive, in order."""
    from lemely.web.routers.teacher import _recent_activity

    records = [
        PaperRecord(
            student_id=_STUDENT_ID,
            metadata=_metadata(),
            awarded_marks=i,
            maximum_marks=10,
            percentage=float(i * 10),
            grade="B",
            weak_areas=[],
            recorded_at=f"2026-08-{i:02d}T10:00:00+00:00",
            origin="past_paper",
        )
        for i in range(1, 11)
    ]
    history = StudentHistory(student_id=_STUDENT_ID, records=records)

    activity = _recent_activity([(history, "Ziad")], limit=8)

    assert len(activity) == 8
    assert [a.recordedAt for a in activity] == sorted(
        (r.recorded_at for r in records), reverse=True
    )[:8]


def test_overview_recent_activity_scopes_to_each_teachers_own_classes(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """Two teachers with disjoint classes: neither's recent activity leaks to the other."""
    teacher_a = _seed_user(pg_sessionmaker, Role.teacher)
    teacher_b = _seed_user(pg_sessionmaker, Role.teacher)
    class_a = class_service.create_class(teacher_a, "A's class")
    class_b = class_service.create_class(teacher_b, "B's class")
    assert class_a.join_code is not None
    assert class_b.join_code is not None
    student_a = _join_student(pg_sessionmaker, class_service, class_a.join_code, "Student A")
    student_b = _join_student(pg_sessionmaker, class_service, class_b.join_code, "Student B")
    _seed_history_record(history_store, str(student_a), percentage=80.0, grade="B")
    _seed_history_record(history_store, str(student_b), percentage=90.0, grade="A")

    _use_class_service(client, class_service)

    _auth_as(client, teacher_a, Role.teacher)
    body_a = client.get("/api/teacher/overview").json()
    names_a = {a["studentName"] for a in body_a["recentActivity"]}
    assert names_a == {"Student A"}

    _auth_as(client, teacher_b, Role.teacher)
    body_b = client.get("/api/teacher/overview").json()
    names_b = {a["studentName"] for a in body_b["recentActivity"]}
    assert names_b == {"Student B"}


# ---------------------------------------------------------------------------
# Student detail (teacher view) — T-05 (P3.3).
# ---------------------------------------------------------------------------


def test_student_detail_happy_path_payload_shape(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    student = _join_student(pg_sessionmaker, class_service, cls.join_code, "Amelia")
    _seed_history_record(history_store, str(student), percentage=72.0, grade="B")
    _seed_history_record(history_store, str(student), percentage=90.0, grade="A")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    resp = client.get(f"/api/teacher/students/{student}")
    assert resp.status_code == 200
    body = resp.json()
    assert body["studentId"] == str(student)
    assert body["displayName"] == "Amelia"
    assert len(body["attempts"]) == 2
    # Newest first.
    assert body["attempts"][0]["grade"] == "A"
    assert body["subjects"][0]["predictedGrade"] == "A"
    assert body["subjects"][0]["paperCount"] == 2
    assert len(body["trend"]) == 2
    assert body["engagement"]["totalPapers"] == 2
    assert body["engagement"]["daysSinceLastSubmission"] == 0
    assert "integrity" not in body  # deliberately omitted: no backend source (P3.3)


def test_student_detail_carries_at_risk_status(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    student = _join_student(pg_sessionmaker, class_service, cls.join_code, "Ziad")
    _seed_history_record(history_store, str(student), percentage=72.0, grade="B")
    _seed_history_record(history_store, str(student), percentage=65.0, grade="C")
    _seed_history_record(history_store, str(student), percentage=58.0, grade="D")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    body = client.get(f"/api/teacher/students/{student}").json()
    assert body["isAtRisk"] is True
    assert body["atRiskFlags"][0]["reason"] == "declining_trend"


def test_student_detail_unenrolled_student_is_403(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
) -> None:
    """A real user who is simply not in any of the caller's classes -> 403."""
    teacher_a = _seed_user(pg_sessionmaker, Role.teacher)
    teacher_b = _seed_user(pg_sessionmaker, Role.teacher)
    class_b = class_service.create_class(teacher_b, "B's class")
    assert class_b.join_code is not None
    other_teachers_student = _join_student(
        pg_sessionmaker, class_service, class_b.join_code, "Not Mine"
    )

    _use_class_service(client, class_service)
    _auth_as(client, teacher_a, Role.teacher)
    resp = client.get(f"/api/teacher/students/{other_teachers_student}")
    assert resp.status_code == 403
    assert "Not Mine" not in resp.text


def test_student_detail_unknown_id_is_404(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], class_service: ClassService
) -> None:
    """An id matching no user anywhere is a 404, distinct from "not my student"."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    resp = client.get(f"/api/teacher/students/{uuid.uuid4()}")
    assert resp.status_code == 404


def test_student_detail_malformed_id_is_4xx_not_500(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], class_service: ClassService
) -> None:
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    resp = client.get("/api/teacher/students/not-a-uuid")
    assert 400 <= resp.status_code < 500


def test_student_detail_platform_admin_gets_403_no_super_role_bypass(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], class_service: ClassService
) -> None:
    """platform_admin sees no classes (D1.6/D1.10), so every student is 403 for them."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    admin_id = _seed_user(pg_sessionmaker, Role.platform_admin)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    student = _join_student(pg_sessionmaker, class_service, cls.join_code, "Amelia")

    _use_class_service(client, class_service)
    _auth_as(client, admin_id, Role.platform_admin)
    resp = client.get(f"/api/teacher/students/{student}")
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# At-risk list — T-06 (P3.3).
# ---------------------------------------------------------------------------


def test_at_risk_list_happy_path(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    ziad = _join_student(pg_sessionmaker, class_service, cls.join_code, "Ziad")
    amelia = _join_student(pg_sessionmaker, class_service, cls.join_code, "Amelia")
    _seed_history_record(history_store, str(ziad), percentage=72.0, grade="B")
    _seed_history_record(history_store, str(ziad), percentage=65.0, grade="C")
    _seed_history_record(history_store, str(ziad), percentage=58.0, grade="D")
    _seed_history_record(history_store, str(amelia), percentage=90.0, grade="A")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    body = client.get("/api/teacher/at-risk").json()
    names = {s["displayName"] for s in body["students"]}
    assert names == {"Ziad"}
    row = next(s for s in body["students"] if s["displayName"] == "Ziad")
    assert row["classId"] == str(cls.class_id)
    assert row["className"] == "Physics 10A"
    assert row["flags"][0]["reason"] == "declining_trend"


def test_at_risk_list_filters_by_reason(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    from datetime import UTC, datetime, timedelta

    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    declining = _join_student(pg_sessionmaker, class_service, cls.join_code, "Declining")
    inactive = _join_student(pg_sessionmaker, class_service, cls.join_code, "Inactive")
    _seed_history_record(history_store, str(declining), percentage=72.0, grade="B")
    _seed_history_record(history_store, str(declining), percentage=65.0, grade="C")
    _seed_history_record(history_store, str(declining), percentage=58.0, grade="D")
    stale = (datetime.now(UTC) - timedelta(days=20)).isoformat()
    _seed_history_record(
        history_store, str(inactive), percentage=95.0, grade="A*", recorded_at=stale
    )

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    body = client.get("/api/teacher/at-risk?reason=inactive").json()
    assert {s["displayName"] for s in body["students"]} == {"Inactive"}


def test_at_risk_list_sorted_by_severity_flag_count_then_worst_grade(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """More flags first; among equally-flagged students, the worse grade first."""
    from datetime import UTC, datetime, timedelta

    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    # One flag only (declining trend), grade C.
    one_flag = _join_student(pg_sessionmaker, class_service, cls.join_code, "OneFlag")
    _seed_history_record(history_store, str(one_flag), percentage=72.0, grade="B")
    _seed_history_record(history_store, str(one_flag), percentage=65.0, grade="C")
    _seed_history_record(history_store, str(one_flag), percentage=59.0, grade="C")
    # Two flags (declining trend + inactive), grade D — must sort first.
    two_flags = _join_student(pg_sessionmaker, class_service, cls.join_code, "TwoFlags")
    stale = (datetime.now(UTC) - timedelta(days=20)).isoformat()
    _seed_history_record(history_store, str(two_flags), percentage=80.0, grade="B")
    _seed_history_record(history_store, str(two_flags), percentage=70.0, grade="C")
    _seed_history_record(
        history_store, str(two_flags), percentage=60.0, grade="D", recorded_at=stale
    )

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    body = client.get("/api/teacher/at-risk").json()
    names_in_order = [s["displayName"] for s in body["students"]]
    assert names_in_order == ["TwoFlags", "OneFlag"]


def test_at_risk_list_never_shows_another_teachers_students(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher_a = _seed_user(pg_sessionmaker, Role.teacher)
    teacher_b = _seed_user(pg_sessionmaker, Role.teacher)
    class_a = class_service.create_class(teacher_a, "A's class")
    class_b = class_service.create_class(teacher_b, "B's class")
    assert class_a.join_code is not None
    assert class_b.join_code is not None
    student_b = _join_student(pg_sessionmaker, class_service, class_b.join_code, "B's Student")
    _seed_history_record(history_store, str(student_b), percentage=72.0, grade="B")
    _seed_history_record(history_store, str(student_b), percentage=65.0, grade="C")
    _seed_history_record(history_store, str(student_b), percentage=58.0, grade="D")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_a, Role.teacher)
    body = client.get("/api/teacher/at-risk").json()
    assert body["students"] == []


def test_at_risk_list_platform_admin_sees_none(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], class_service: ClassService
) -> None:
    admin_id = _seed_user(pg_sessionmaker, Role.platform_admin)
    _use_class_service(client, class_service)
    _auth_as(client, admin_id, Role.platform_admin)
    assert client.get("/api/teacher/at-risk").json()["students"] == []


# ---------------------------------------------------------------------------
# Acknowledge / un-acknowledge an at-risk flag — T-06 (P3.4b, D3.5).
# ---------------------------------------------------------------------------


def _declining_student(
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
    join_code: str,
    display_name: str,
) -> uuid.UUID:
    """Seed a student enrolled via ``join_code`` with a firing declining-trend flag."""
    student = _join_student(pg_sessionmaker, class_service, join_code, display_name)
    _seed_history_record(history_store, str(student), percentage=72.0, grade="B")
    _seed_history_record(history_store, str(student), percentage=65.0, grade="C")
    _seed_history_record(history_store, str(student), percentage=58.0, grade="D")
    return student


def test_acknowledge_at_risk_flag_happy_path(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """Acknowledging a currently-firing flag tags it with who/when/note."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    ziad = _declining_student(pg_sessionmaker, class_service, history_store, cls.join_code, "Ziad")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    resp = client.post(
        f"/api/teacher/at-risk/{ziad}/acknowledge",
        json={"reason": "declining_trend", "note": "spoke to parents"},
    )
    assert resp.status_code == 200
    flag = resp.json()
    assert flag["reason"] == "declining_trend"
    assert flag["acknowledged"] is not None
    assert flag["acknowledged"]["acknowledgedBy"] == str(teacher_id)
    assert flag["acknowledged"]["note"] == "spoke to parents"
    assert flag["acknowledged"]["acknowledgedAt"]

    # And it reads back acknowledged on the list too — never a second,
    # independently-derived acknowledged state (D3.5's "how to apply").
    body = client.get("/api/teacher/at-risk").json()
    ziad_row = next(s for s in body["students"] if s["displayName"] == "Ziad")
    ziad_flag = next(f for f in ziad_row["flags"] if f["reason"] == "declining_trend")
    assert ziad_flag["acknowledged"] is not None
    assert ziad_flag["acknowledged"]["note"] == "spoke to parents"


def test_acknowledge_flag_not_removed_from_response(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """D3.5: acknowledging tags a flag, it never disappears from the unfiltered list."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    ziad = _declining_student(pg_sessionmaker, class_service, history_store, cls.join_code, "Ziad")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    client.post(f"/api/teacher/at-risk/{ziad}/acknowledge", json={"reason": "declining_trend"})

    body = client.get("/api/teacher/at-risk").json()
    assert any(s["displayName"] == "Ziad" for s in body["students"])
    body_overview = client.get("/api/teacher/overview").json()
    assert any(s["name"] == "Ziad" for s in body_overview["atRisk"])


def test_acknowledge_reason_not_firing_is_422(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """You cannot acknowledge a signal that was never raised (D3.5)."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    # Healthy, improving student: no flags fire at all.
    amelia = _join_student(pg_sessionmaker, class_service, cls.join_code, "Amelia")
    _seed_history_record(history_store, str(amelia), percentage=80.0, grade="A")
    _seed_history_record(history_store, str(amelia), percentage=90.0, grade="A")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    resp = client.post(
        f"/api/teacher/at-risk/{amelia}/acknowledge", json={"reason": "declining_trend"}
    )
    assert resp.status_code == 422


def test_acknowledge_unrecognised_reason_is_422(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    ziad = _declining_student(pg_sessionmaker, class_service, history_store, cls.join_code, "Ziad")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    resp = client.post(
        f"/api/teacher/at-risk/{ziad}/acknowledge", json={"reason": "not_a_real_reason"}
    )
    assert resp.status_code == 422


def test_acknowledge_out_of_scope_student_is_403(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """Teacher A cannot acknowledge a flag for teacher B's student (D3.5 tenancy)."""
    teacher_a = _seed_user(pg_sessionmaker, Role.teacher)
    teacher_b = _seed_user(pg_sessionmaker, Role.teacher)
    class_b = class_service.create_class(teacher_b, "B's class")
    assert class_b.join_code is not None
    student_b = _declining_student(
        pg_sessionmaker, class_service, history_store, class_b.join_code, "B's Student"
    )

    _use_class_service(client, class_service)
    _auth_as(client, teacher_a, Role.teacher)
    resp = client.post(
        f"/api/teacher/at-risk/{student_b}/acknowledge", json={"reason": "declining_trend"}
    )
    assert resp.status_code == 403

    # And teacher B's own view of the flag is untouched — still unacknowledged.
    _auth_as(client, teacher_b, Role.teacher)
    body = client.get("/api/teacher/at-risk").json()
    row = next(s for s in body["students"] if s["displayName"] == "B's Student")
    flag = next(f for f in row["flags"] if f["reason"] == "declining_trend")
    assert flag["acknowledged"] is None


def test_acknowledge_unknown_student_id_is_404(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], class_service: ClassService
) -> None:
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    resp = client.post(
        f"/api/teacher/at-risk/{uuid.uuid4()}/acknowledge", json={"reason": "declining_trend"}
    )
    assert resp.status_code == 404


def test_unacknowledge_removes_tag(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    ziad = _declining_student(pg_sessionmaker, class_service, history_store, cls.join_code, "Ziad")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    client.post(f"/api/teacher/at-risk/{ziad}/acknowledge", json={"reason": "declining_trend"})

    resp = client.delete(f"/api/teacher/at-risk/{ziad}/acknowledge/declining_trend")
    assert resp.status_code == 204

    body = client.get("/api/teacher/at-risk").json()
    row = next(s for s in body["students"] if s["displayName"] == "Ziad")
    flag = next(f for f in row["flags"] if f["reason"] == "declining_trend")
    assert flag["acknowledged"] is None


def test_unacknowledge_idempotent_when_never_acknowledged(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    ziad = _declining_student(pg_sessionmaker, class_service, history_store, cls.join_code, "Ziad")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    resp = client.delete(f"/api/teacher/at-risk/{ziad}/acknowledge/declining_trend")
    assert resp.status_code == 204


def test_unacknowledge_out_of_scope_student_is_403(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    teacher_a = _seed_user(pg_sessionmaker, Role.teacher)
    teacher_b = _seed_user(pg_sessionmaker, Role.teacher)
    class_b = class_service.create_class(teacher_b, "B's class")
    assert class_b.join_code is not None
    student_b = _declining_student(
        pg_sessionmaker, class_service, history_store, class_b.join_code, "B's Student"
    )

    _use_class_service(client, class_service)
    _auth_as(client, teacher_a, Role.teacher)
    resp = client.delete(f"/api/teacher/at-risk/{student_b}/acknowledge/declining_trend")
    assert resp.status_code == 403


def test_at_risk_list_acknowledged_filter(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """``?acknowledged=true|false`` filters; omitted returns both (P3.4b)."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    acked = _declining_student(
        pg_sessionmaker, class_service, history_store, cls.join_code, "Acked"
    )
    _declining_student(pg_sessionmaker, class_service, history_store, cls.join_code, "Unacked")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    client.post(f"/api/teacher/at-risk/{acked}/acknowledge", json={"reason": "declining_trend"})

    both = client.get("/api/teacher/at-risk").json()
    assert {s["displayName"] for s in both["students"]} == {"Acked", "Unacked"}

    only_acked = client.get("/api/teacher/at-risk?acknowledged=true").json()
    assert {s["displayName"] for s in only_acked["students"]} == {"Acked"}

    only_unacked = client.get("/api/teacher/at-risk?acknowledged=false").json()
    assert {s["displayName"] for s in only_unacked["students"]} == {"Unacked"}


def test_acknowledgement_consistent_across_overview_detail_and_list(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """The same flag reports the same acknowledged state on T-01, T-05, T-06 (D3.5)."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    ziad = _declining_student(pg_sessionmaker, class_service, history_store, cls.join_code, "Ziad")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    client.post(
        f"/api/teacher/at-risk/{ziad}/acknowledge",
        json={"reason": "declining_trend", "note": "watching closely"},
    )

    overview = client.get("/api/teacher/overview").json()
    overview_flag = next(
        f
        for s in overview["atRisk"]
        if s["name"] == "Ziad"
        for f in s["flags"]
        if f["reason"] == "declining_trend"
    )
    detail = client.get(f"/api/teacher/students/{ziad}").json()
    detail_flag = next(f for f in detail["atRiskFlags"] if f["reason"] == "declining_trend")
    at_risk_list = client.get("/api/teacher/at-risk").json()
    list_flag = next(
        f
        for s in at_risk_list["students"]
        if s["displayName"] == "Ziad"
        for f in s["flags"]
        if f["reason"] == "declining_trend"
    )

    for flag in (overview_flag, detail_flag, list_flag):
        assert flag["acknowledged"] is not None
        assert flag["acknowledged"]["note"] == "watching closely"
        assert flag["acknowledged"]["acknowledgedBy"] == str(teacher_id)


def test_acknowledged_flag_reraises_unacknowledged_on_further_decline(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """The key D3.5 regression: acknowledge a declining-trend flag, then add a
    further-declined paper — the flag must come back unacknowledged. This is
    the whole point of evidence-scoping: a student who declines *further*
    after being acknowledged is a genuinely new signal."""
    teacher_id = _seed_user(pg_sessionmaker, Role.teacher)
    cls = class_service.create_class(teacher_id, "Physics 10A")
    assert cls.join_code is not None
    ziad = _declining_student(pg_sessionmaker, class_service, history_store, cls.join_code, "Ziad")

    _use_class_service(client, class_service)
    _auth_as(client, teacher_id, Role.teacher)
    resp = client.post(
        f"/api/teacher/at-risk/{ziad}/acknowledge", json={"reason": "declining_trend"}
    )
    assert resp.status_code == 200
    assert resp.json()["acknowledged"] is not None

    # Confirm it reads acknowledged before the new evidence lands.
    before = client.get("/api/teacher/at-risk").json()
    before_flag = next(
        f
        for s in before["students"]
        if s["displayName"] == "Ziad"
        for f in s["flags"]
        if f["reason"] == "declining_trend"
    )
    assert before_flag["acknowledged"] is not None

    # A further decline: window shifts from 72->65->58 to 65->58->50.
    _seed_history_record(history_store, str(ziad), percentage=50.0, grade="D")

    after = client.get("/api/teacher/at-risk").json()
    after_flag = next(
        f
        for s in after["students"]
        if s["displayName"] == "Ziad"
        for f in s["flags"]
        if f["reason"] == "declining_trend"
    )
    assert after_flag["acknowledged"] is None
    # New evidence: the flag itself still fires (still at risk), just unacked.
    assert after_flag["evidence"]["percentages"] == [65.0, 58.0, 50.0]


def test_acknowledgement_is_per_teacher_not_global(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    class_service: ClassService,
    history_store: HistoryStore,
) -> None:
    """D3.5's per-teacher rule, pinned through the API and not just the service.

    Two teachers who *both* legitimately see the same student — so this is
    about acknowledgement scoping, not tenancy (which
    ``test_acknowledge_out_of_scope_student_is_403`` already covers). Teacher
    A acknowledging must not blind teacher B, who carries their own
    responsibility for that student; B must still see the flag, and see it as
    unacknowledged, with no trace of A's note.
    """
    teacher_a = _seed_user(pg_sessionmaker, Role.teacher)
    teacher_b = _seed_user(pg_sessionmaker, Role.teacher)
    class_a = class_service.create_class(teacher_a, "Physics 10A")
    class_b = class_service.create_class(teacher_b, "Physics 10B")
    assert class_a.join_code is not None
    assert class_b.join_code is not None
    ziad = _declining_student(
        pg_sessionmaker, class_service, history_store, class_a.join_code, "Ziad"
    )
    # The same student also sits in teacher B's class.
    class_service.join_by_code(ziad, class_b.join_code)

    _use_class_service(client, class_service)
    _auth_as(client, teacher_a, Role.teacher)
    resp = client.post(
        f"/api/teacher/at-risk/{ziad}/acknowledge",
        json={"reason": "declining_trend", "note": "spoke to his mother"},
    )
    assert resp.status_code == 200

    def _flag(payload: dict) -> dict:  # type: ignore[type-arg]
        return next(
            f
            for s in payload["students"]
            if s["displayName"] == "Ziad"
            for f in s["flags"]
            if f["reason"] == "declining_trend"
        )

    a_flag = _flag(client.get("/api/teacher/at-risk").json())
    assert a_flag["acknowledged"] is not None
    assert a_flag["acknowledged"]["note"] == "spoke to his mother"

    _auth_as(client, teacher_b, Role.teacher)
    b_payload = client.get("/api/teacher/at-risk").json()
    b_flag = _flag(b_payload)
    # Still surfaced to B, and still unacknowledged for B.
    assert b_flag["acknowledged"] is None
    assert "spoke to his mother" not in json.dumps(b_payload)

    # B's own filter agrees: the flag is unacknowledged from where B stands.
    unacked = client.get("/api/teacher/at-risk?acknowledged=false").json()
    assert any(s["displayName"] == "Ziad" for s in unacked["students"])
    acked = client.get("/api/teacher/at-risk?acknowledged=true").json()
    assert all(s["displayName"] != "Ziad" for s in acked["students"])


# ---------------------------------------------------------------------------
# Fail closed: a paper the binding gate rejected is never published.
# ---------------------------------------------------------------------------

_HELD_SENTENCE = (
    "We could not match some answers to their questions, so this paper has not been marked. "
    "Please check every page is included and in order, then run it again or upload it again."
)


def _held_extraction() -> ExtractedAnswers:
    from lemely.core.binding import BindingCheck, BindingReport

    return ExtractedAnswers(
        paper_id="p",
        source_scan="scan.pdf",
        answers=[],
        binding=BindingReport(
            binder="label",
            verdict="hold",
            checks=[
                BindingCheck(
                    id="G1", passed=False, scope="paper", detail="DISTINCTIVE reason, question 2."
                )
            ],
        ),
    )


def test_teacher_console_held_paper_is_failed_with_the_binding_message_and_no_prefix(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    marked: list[object] = []
    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", lambda *_a, **_k: _held_extraction())
    monkeypatch.setattr(grading_service, "grade_paper", lambda *_a, **_k: marked.append(1))

    with structlog.testing.capture_logs() as logs:
        row = _settle(paper_repo, _upload(client))

    assert marked == []
    assert teacher._row_kind(row) == "failed"
    assert row.error == _HELD_SENTENCE
    assert row.report is None
    (held,) = [e for e in logs if e["event"] == "binding_held"]
    assert held["paper_id"] == str(row.id)
    assert held["verdict"] == "hold"
    assert held["stage"] == "before_marking"
    assert held["failed_checks"] == ["G1"]


def test_teacher_console_paper_held_after_marking_is_failed_and_stores_no_report(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    def _held_by_marking(*_a: object, **_k: object) -> None:
        raise grading_service.BindingHeldError(_held_extraction().binding, "after_marking")  # type: ignore[arg-type]

    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", lambda *_a, **_k: {"5b": "42"})
    monkeypatch.setattr(grading_service, "grade_paper", _held_by_marking)

    row = _settle(paper_repo, _upload(client))

    assert teacher._row_kind(row) == "failed"
    assert row.error == _HELD_SENTENCE
    assert row.report is None


def test_regrade_held_paper_is_failed_with_the_binding_message(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``regrade_paper`` queues the very same job, so a regrade is held the same way."""
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    report = _report(needs_review=False, grade="A")
    extractions = iter([{"5b": "42"}, _held_extraction()])
    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", lambda *_a, **_k: next(extractions))
    monkeypatch.setattr(grading_service, "grade_paper", lambda *_a, **_k: report)

    paper_id = _upload(client)
    assert teacher._row_kind(_settle(paper_repo, paper_id)) == "graded"

    assert client.post(f"/api/papers/{paper_id}/regrade").status_code == 202
    row = _settle(paper_repo, paper_id)

    assert teacher._row_kind(row) == "failed"
    assert row.error == _HELD_SENTENCE


def test_teacher_console_paper_with_a_pass_verdict_is_graded_as_before(
    client: TestClient, paper_repo: TeacherPaperRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass verdict publishes: the paper is graded, with no error on the row."""
    from lemely.core.binding import BindingCheck, BindingReport
    from lemely.web.routers import student as student_router
    from lemely.web.services import grading as grading_service

    plain = _report(needs_review=False, grade="A")
    passing = BindingReport(
        binder="label",
        verdict="pass",
        checks=[BindingCheck(id="G5", passed=False, scope="question", detail="one leaf")],
    )
    report = plain.model_copy(
        update={"correction": plain.correction.model_copy(update={"binding": passing})}
    )
    monkeypatch.setattr(student_router, "resolve_mark_scheme", lambda *_a, **_k: _scheme())
    monkeypatch.setattr(grading_service, "extract_answers", lambda *_a, **_k: {"5b": "42"})
    monkeypatch.setattr(grading_service, "grade_paper", lambda *_a, **_k: report)

    row = _settle(paper_repo, _upload(client))

    assert teacher._row_kind(row) == "graded"
    assert row.error is None and row.report is not None


def _lifecycle_world(
    sm: sessionmaker[Session],
    repo: TeacherPaperRepository,
    storage: FakeStorageBackend,
    teacher: uuid.UUID,
) -> dict[str, str]:
    """One paper per lifecycle state, ids keyed by state (plus a resolved-review paper)."""
    from lemely.db.models import SchoolClass, TeacherUploadBatch

    def calm() -> AccuracyReport:
        return _report(needs_review=False, confidence_score=0.95)

    ids = {
        "review": _seed_graded_paper(
            repo, storage, teacher, _report(needs_review=True, plagiarism_flagged=True)
        ),
        "resolved": _seed_graded_paper(repo, storage, teacher, _report(needs_review=True)),
        "waiting": _seed_graded_paper(repo, storage, teacher, calm()),
        "released": _seed_graded_paper(repo, storage, teacher, calm()),
        "failed": _seed_graded_paper(repo, storage, teacher, calm()),
    }
    student = uuid.uuid4()
    open_batch, released_batch = uuid.uuid4(), uuid.uuid4()
    with sm.begin() as session:
        session.add(
            User(
                id=student,
                email=f"{student.hex}@e.com",
                role=Role.student,
                display_name="Ahmed Said",
            )
        )
        klass = SchoolClass(id=uuid.uuid4(), teacher_id=teacher, name="C1")
        session.add(klass)
        session.flush()
        session.add(ClassEnrollment(class_id=klass.id, student_id=student))
        session.add(TeacherUploadBatch(id=open_batch, uploaded_by=teacher))
        session.add(
            TeacherUploadBatch(
                id=released_batch,
                uploaded_by=teacher,
                released_at=datetime.now(UTC),
                released_by=teacher,
            )
        )
        session.flush()
        for key, batch, link, sid in (
            ("review", open_batch, "weak", None),
            ("resolved", open_batch, "confirmed", student),
            ("waiting", open_batch, "declined", None),
            ("released", released_batch, "auto", student),
        ):
            session.execute(
                sa.update(TeacherPaper)
                .where(TeacherPaper.id == uuid.UUID(ids[key]))
                .values(batch_id=batch, link_state=link, student_id=sid)
            )
        # ``finish`` already queued the open items of a needs-review report; the "resolved"
        # paper's are closed, as a teacher finishing the review would leave them.
        session.execute(
            sa.update(ReviewQueueItem)
            .where(ReviewQueueItem.teacher_paper_id == uuid.UUID(ids["resolved"]))
            .values(status=ReviewStatus.resolved)
        )
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == uuid.UUID(ids["failed"]))
            .values(status=UploadStatus.failed, error="boom")
        )
    ids["student"] = str(student)
    return ids


def test_list_papers_lifecycle_link_and_tabs(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
) -> None:
    """Each lifecycle state, the link shaping, the review counts and the tab counts."""
    ids = _lifecycle_world(pg_sessionmaker, paper_repo, storage_backend, teacher_user)
    body = client.get("/api/papers").json()
    by_id = {p["id"]: p for p in body["papers"]}

    review = by_id[ids["review"]]
    assert review["lifecycle"] == "review"
    assert review["openReviewCount"] == 2
    assert review["openReviewQuestionCount"] == 1
    with pg_sessionmaker() as session:
        oldest = session.scalars(
            select(ReviewQueueItem.id)
            .where(
                ReviewQueueItem.teacher_paper_id == uuid.UUID(ids["review"]),
                ReviewQueueItem.status == ReviewStatus.open,
            )
            .order_by(ReviewQueueItem.created_at, ReviewQueueItem.id)
        ).first()
    assert review["reviewItemId"] == str(oldest)
    assert review["needsReview"] is True
    assert review["batchId"] is not None
    assert review["link"] == {"state": "weak", "studentId": None, "studentName": None}
    assert review["attemptId"] is None
    assert review["uploadedAt"]

    # A finished review is "waiting to release", not "needs review".
    resolved = by_id[ids["resolved"]]
    assert resolved["lifecycle"] == "waiting"
    assert resolved["needsReview"] is False
    assert resolved["openReviewCount"] == 0
    assert resolved["openReviewQuestionCount"] == 0
    assert resolved["reviewItemId"] is None
    assert resolved["link"] == {
        "state": "confirmed",
        "studentId": ids["student"],
        "studentName": "Ahmed Said",
    }

    assert by_id[ids["waiting"]]["lifecycle"] == "waiting"
    assert by_id[ids["waiting"]]["link"]["state"] == "declined"
    assert by_id[ids["released"]]["lifecycle"] == "released"
    assert by_id[ids["released"]]["link"]["studentName"] == "Ahmed Said"
    failed = by_id[ids["failed"]]
    assert failed["lifecycle"] == "failed"
    assert failed["link"] is None
    assert failed["batchId"] is None

    counts = {t["id"]: t["count"] for t in body["tabs"]}
    assert counts == {"all": "5", "processing": "0", "review": "1", "waiting": "2", "released": "1"}
    assert [t["label"] for t in body["tabs"]] == [
        "All",
        "Marking",
        "Needs review",
        "Waiting to release",
        "Released",
    ]


def test_list_papers_released_attempt_and_processing(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    paper_repo: TeacherPaperRepository,
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
) -> None:
    """A paper with a released attempt is released and carries its id; a running one is marking."""
    ids = _lifecycle_world(pg_sessionmaker, paper_repo, storage_backend, teacher_user)
    pid = uuid.uuid4()
    paper_repo.create(
        paper_id=pid,
        uploaded_by=teacher_user,
        storage_path=f"teacher/{teacher_user}/{pid.hex}/scan.pdf",
        scheme_storage_path=None,
        original_filename="scan.pdf",
        content_type="application/pdf",
        byte_size=1,
    )
    paper_repo.claim_run(pid)
    attempt_id = uuid.uuid4()
    with pg_sessionmaker.begin() as session:
        session.add(
            Attempt(
                id=attempt_id,
                user_id=uuid.UUID(ids["student"]),
                origin=AttemptOrigin.past_paper,
                recorded_at=datetime.now(UTC),
                awarded_marks=2,
                maximum_marks=4,
                percentage=50,
            )
        )
        session.flush()
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == uuid.UUID(ids["waiting"]))
            .values(result_attempt_id=attempt_id)
        )
    by_id = {p["id"]: p for p in client.get("/api/papers").json()["papers"]}
    assert by_id[ids["waiting"]]["lifecycle"] == "released"
    assert by_id[ids["waiting"]]["attemptId"] == str(attempt_id)
    assert by_id[str(pid)]["lifecycle"] == "processing"


def test_teacher_mark_override_shows_in_console_reads_and_survives_regrade(
    client: TestClient,
    paper_repo: TeacherPaperRepository,
    pg_sessionmaker: sessionmaker[Session],
    storage_backend: FakeStorageBackend,
    teacher_user: uuid.UUID,
) -> None:
    """A console mark override reaches paper detail and queue reads; the AI report stays intact."""
    from lemely.db.models.ops import ConsoleQuestionOverride

    report = _report(awarded=1, maximum=4, question_ids=("5b", "6a"))
    pid = _seed_graded_paper(paper_repo, storage_backend, teacher_user, report)
    with pg_sessionmaker.begin() as session:
        session.add(
            ConsoleQuestionOverride(
                teacher_paper_id=uuid.UUID(pid),
                question_id="5b",
                awarded_marks=3,
                actor_id=teacher_user,
            )
        )

    body = client.get(f"/api/papers/{pid}").json()
    assert {q["questionId"]: q["awardedMarks"] for q in body["questions"]} == {"5b": 3, "6a": 1}
    assert body["awardedMarks"] == 4
    assert sum(a["marksLost"] for a in body["weakAreas"]) == 4
    rows = client.get("/api/grading/queue").json()["rows"]
    queue = {r["questionId"]: r["awardedMarks"] for r in rows}
    assert queue["5b"] == 3

    paper_repo.claim_run(uuid.UUID(pid))
    paper_repo.finish(uuid.UUID(pid), report, run_token=paper_repo.run_token(uuid.UUID(pid)))
    again = client.get(f"/api/papers/{pid}").json()
    assert again["awardedMarks"] == 4
    raw = paper_repo.get(uuid.UUID(pid))
    assert raw is not None and raw.report is not None
    assert raw.report.correction.awarded_marks == 2
