"""End-to-end tests for the student self-mark flow (P2.1).

Real Postgres through the TestClient, Gemini fully mocked. The mark scheme is a
deterministic MCQ scheme and answer extraction is monkeypatched to a canned
:class:`ExtractedAnswers`, so marking is 100% offline — no network, no key. The
tests drive the SSE ``/correct`` stream, then assert the persisted attempt +
per-question results + review-queue rows in Postgres, plus the ownership 404s and
role 403s.
"""

from __future__ import annotations

import itertools
import json
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
import structlog.testing
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.core.binding import BindingCheck, BindingReport
from lemely.core.loose_schemas import MarkScheme
from lemely.core.schemas import (
    AccuracyReport,
    ConfidenceBand,
    CorrectedQuestion,
    CorrectionResult,
    ExamMetadata,
    ExtractedAnswer,
    ExtractedAnswers,
    GradePrediction,
    WeaknessReport,
)
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.base import Base
from lemely.db.deletion_repo import PaperDeletionService
from lemely.db.marking_progress_repo import MarkingProgressRepository
from lemely.db.models import User
from lemely.db.models.attempts import Attempt, QuestionResult
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.usage import UsageJobStatus
from lemely.db.notification_prefs_repo import NotificationPreferencesService
from lemely.db.notification_repo import NotificationService
from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
from lemely.db.session import INCLUDE_DELETED
from lemely.db.upload_repo import StudentUploadRepository
from lemely.io import scheme_parse
from lemely.io.gemini import GeminiClient, run_paid_call_guard
from lemely.io.scheme_parse import SchemeReadFailedError
from lemely.runtime import sandbox
from lemely.runtime.config import DatabaseSettings, Settings, load_settings
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_attempt_repo,
    get_auth_context,
    get_gemini_client,
    get_notification_service,
    get_push_transport,
    get_scheme_corpus_repo,
    get_settings,
    get_storage_backend,
    get_student_upload_repo,
    get_user_mirror,
)
from lemely.web.push import RecordingPushTransport
from lemely.web.routers import student
from lemely.web.routers.student import resolve_mark_scheme
from lemely.web.services.marking_progress import get_marking_progress_repo
from lemely.web.upload_utils import check_upload_cap
from lemely.web.usage import UsageMeter, get_usage_meter
from tests.fakes_scheme_pdfs import synthetic_theory_scheme_pdf
from tests.sandbox_fixtures import in_process_sandbox, sandboxed  # noqa: F401
from tests.storage_fakes import FakeStorageBackend
from tests.usage_helpers import enforcing_meter, give, jobs_for, seed_catalogue

if TYPE_CHECKING:
    from collections.abc import Iterator


# ---------------------------------------------------------------------------
# Postgres fixture (throwaway DB; skips when unreachable).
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


def _seed_user(sm: sessionmaker[Session], role: Role = Role.student) -> str:
    uid = uuid.uuid4()
    with sm.begin() as session:
        # Issue #10 / D7.5: `POST /student/correct` now soft-gates on a
        # verified email (`lemely.web.deps.require_verified_email`). This
        # file's whole subject is the correction pipeline, not verification,
        # so every seeded user is pre-verified — the alternative would be
        # every test below failing on a 403 this file was never about.
        session.add(
            User(id=uid, email=f"{uid}@example.com", role=role, email_verified_at=datetime.now(UTC))
        )
    return str(uid)


class _PgUserMirror:
    """Minimal ``UserMirror`` bound to this file's throwaway sessionmaker.

    ``require_verified_email`` (new, issue #10) reads the mirror directly;
    without this override the route would fall back to the real,
    unoverridden ``DbUserMirror`` against the default configured database —
    not the throwaway one this file's ``student_id`` actually lives in — and
    see nothing, gating every request in this file at 403. Only ``get_by_id``
    is exercised by that dependency; the rest raise so an unexpected call
    surfaces immediately rather than returning a quietly-wrong answer.
    """

    def __init__(self, sm: sessionmaker[Session]) -> None:
        self._sm = sm

    def get_by_id(self, user_id: uuid.UUID) -> User | None:
        with self._sm() as session:
            user = session.get(User, user_id)
            if user is not None:
                session.expunge(user)
            return user

    def get_by_email(self, email: str) -> User | None:  # pragma: no cover - unused here
        raise NotImplementedError

    def upsert(self, *args: object, **kwargs: object) -> None:  # pragma: no cover - unused here
        raise NotImplementedError

    def mark_email_verified(
        self, user_id: uuid.UUID, *, verified_at: datetime
    ) -> None:  # pragma: no cover - unused here
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Settings / app fixtures.
# ---------------------------------------------------------------------------


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Settings with an isolated output_dir and NO gemini key (metadata=None path)."""
    base = load_settings()
    data = base.model_dump()
    data["paths"]["output_dir"] = tmp_path / "outputs"
    # Force the no-key branch so ScanMetadataExtractor is never invoked.
    data["gemini_api_key"] = None
    data["anthropic_api_key"] = None  # the default scan_metadata model is claude-
    return Settings.model_validate(data)


def _mcq_scheme() -> MarkScheme:
    """A two-question MCQ scheme; answer 'A' for q1, 'B' for q2."""
    return MarkScheme.model_validate(
        {
            "metadata": {
                "subject": "Physics",
                "subject_code": "0625",
                "paper_number": 1,
                "paper_variant": 2,
                "session_month": "May/June",
                "session_year": 2020,
                "paper_type": "mcq",
                "maximum_mark": 2,
                "scheme_format": "mcq",
            },
            "questions": [
                {"id": "1", "marks": 1, "type": "mcq", "mcq_answer": "A"},
                {"id": "2", "marks": 1, "type": "mcq", "mcq_answer": "B"},
            ],
        }
    )


def _mcq_scheme_extended() -> MarkScheme:
    """Same two-question MCQ scheme as :func:`_mcq_scheme`, but 0625 paper 2
    ("Multiple Choice (Extended)", ``syllabus_papers.tier="extended"``)
    instead of paper 1 ("Multiple Choice (Core)", ``tier="core"``).

    Cambridge's Core tier is capped at grade C and its component thresholds
    publish no A/B boundary at all, so a Core paper's ``rail_foot`` is always
    ``""`` — see ``test_correct_complete_frame_includes_result_header_fields``.
    This variant exists solely to keep that assertion's "A boundary sat at
    ..." code path under real, data-backed test coverage.
    """
    return MarkScheme.model_validate(
        {
            "metadata": {
                "subject": "Physics",
                "subject_code": "0625",
                "paper_number": 2,
                "paper_variant": 2,
                "session_month": "May/June",
                "session_year": 2020,
                "paper_type": "mcq",
                "maximum_mark": 2,
                "scheme_format": "mcq",
            },
            "questions": [
                {"id": "1", "marks": 1, "type": "mcq", "mcq_answer": "A"},
                {"id": "2", "marks": 1, "type": "mcq", "mcq_answer": "B"},
            ],
        }
    )


def _extracted() -> ExtractedAnswers:
    """One correct answer (q1='A') and one blank (q2=''), so q2 is LOW confidence."""
    return ExtractedAnswers(
        paper_id="paper",
        source_scan="scan.pdf",
        answers=[
            ExtractedAnswer(question_id="1", answer="A", confidence=0.99),
            ExtractedAnswer(question_id="2", answer="", confidence=0.0),
        ],
    )


def _scheme(
    *,
    subject: str = "0625",
    paper: int = 1,
    variant: int = 1,
    month: str = "May/June",
    year: int | None = 2023,
) -> MarkScheme:
    """A minimal, real two-question :class:`MarkScheme` for one paper identity.

    Mirrors ``tests/test_scheme_corpus_repo.py``'s ``_scheme()``, parameterised
    the same way, for the resolver tests below that need the corpus stocked
    with a real, storable scheme.
    """
    from lemely.core.loose_schemas import (
        AnswerPoint,
        MarkSchemeMetadata,
        PaperType,
        Question,
        QuestionType,
        SchemeFormat,
    )
    from lemely.core.loose_schemas import SessionMonth as SchemeSessionMonth

    return MarkScheme(
        metadata=MarkSchemeMetadata(
            subject="Physics",
            subject_code=subject,
            paper_number=paper,
            paper_variant=variant,
            session_month=SchemeSessionMonth(month),
            session_year=year,
            paper_type=PaperType.THEORY_CORE,
            maximum_mark=4,
            scheme_format=SchemeFormat.POINT_BASED,
        ),
        questions=[
            Question(
                id="1",
                marks=2,
                type=QuestionType.RECALL,
                answer_points=[AnswerPoint(id="p1", point="correct", marks=2)],
            ),
            Question(
                id="2",
                marks=2,
                type=QuestionType.RECALL,
                answer_points=[AnswerPoint(id="p1", point="correct", marks=2)],
            ),
        ],
    )


@pytest.fixture
def gemini_client() -> MagicMock:
    """A mocked GeminiClient — never makes network calls."""
    return MagicMock(spec=GeminiClient)


@pytest.fixture
def corpus_repo(pg_sessionmaker: sessionmaker[Session]) -> SchemeCorpusRepository:
    """A :class:`SchemeCorpusRepository` bound to the same throwaway database (spec §4.3)."""
    return SchemeCorpusRepository(pg_sessionmaker)


@pytest.fixture
def client(
    settings: Settings,
    pg_sessionmaker: sessionmaker[Session],
    corpus_repo: SchemeCorpusRepository,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[tuple[TestClient, str, StudentUploadRepository]]:
    """A TestClient wired to real repos over a throwaway DB, Gemini mocked.

    Yields the client, the seeded student's user id (the auth caller), and the
    upload repo so tests can seed / inspect uploads directly.
    """
    student_id = _seed_user(pg_sessionmaker, Role.student)
    upload_repo = StudentUploadRepository(pg_sessionmaker)
    attempt_repo = AttemptRepository(pg_sessionmaker)
    storage_backend = FakeStorageBackend()

    # Deterministic, offline marking: fixed MCQ scheme + canned extraction.
    monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: _mcq_scheme())
    monkeypatch.setattr(student, "extract_answers", lambda *a, **k: _extracted())

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_gemini_client] = lambda: MagicMock(spec=GeminiClient)
    app.dependency_overrides[get_attempt_repo] = lambda: attempt_repo
    app.dependency_overrides[get_student_upload_repo] = lambda: upload_repo
    app.dependency_overrides[get_storage_backend] = lambda: storage_backend
    app.dependency_overrides[get_scheme_corpus_repo] = lambda: corpus_repo
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=student_id, role="student"
    )
    # Issue #10 / D7.5: see `_PgUserMirror`'s own docstring above.
    app.dependency_overrides[get_user_mirror] = lambda: _PgUserMirror(pg_sessionmaker)
    # Task 9 review (Minor 6): unoverridden, this route's `notify_safely`
    # calls resolve `get_notification_service`/`get_push_transport` straight
    # through, landing the `grade_ready`/`at_risk_alert` writes on the
    # ambient dev database — never this test's throwaway one, and swallowed
    # either way by `notify_safely`'s fail-open contract. Binding both here
    # is what makes that write path live in this file's tests at all.
    app.dependency_overrides[get_notification_service] = lambda: NotificationService(
        pg_sessionmaker, NotificationPreferencesService(pg_sessionmaker)
    )
    app.dependency_overrides[get_push_transport] = RecordingPushTransport
    # Without this the run's progress writes land on the ambient dev database.
    app.dependency_overrides[get_marking_progress_repo] = lambda: MarkingProgressRepository(
        pg_sessionmaker
    )
    yield TestClient(app), student_id, upload_repo
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Tests.
# ---------------------------------------------------------------------------


def test_upload_then_correct_persists_attempt(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    api, student_id, _ = client

    # 1. Upload a scan (real endpoint) → paperId.
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert up.status_code == 200, up.text
    paper_id = up.json()["paperId"]

    # 2. Correct it → SSE stream.
    resp = api.post("/api/student/correct", json={"paperId": paper_id})
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    body = resp.text
    assert "marking_progress" in body
    assert '"phase": "complete"' in body
    assert '"grade"' in body
    assert "[DONE]" in body

    # 3. Persistence: one attempt, two question results, one review row (the blank).
    with pg_sessionmaker() as session:
        attempts = session.scalars(select(Attempt)).all()
        assert len(attempts) == 1
        attempt = attempts[0]
        assert str(attempt.user_id) == student_id
        assert attempt.confidence_band is not None

        results = session.scalars(select(QuestionResult).order_by(QuestionResult.question_id)).all()
        assert len(results) == 2

        items = session.scalars(select(ReviewQueueItem)).all()
        # The blank q2 is LOW confidence → one row, and that is the only row.
        #
        # This assertion used to be 2, with a `plagiarism_flag` row alongside:
        # q1's deterministic MCQ answer ("A") is verbatim-identical to the
        # expected answer ("A"), so the advisory plagiarism checker scored it
        # 1.0 and flagged it. That was B3 (D3.19) — a *correct* MCQ answer is
        # always character-identical to the expected one, so the flag fired on
        # every right answer and never on a wrong one. The old expectation
        # pinned the defect, not the behaviour. `apply_integrity_checks` now
        # skips both integrity checks for MCQ questions, so the false row is
        # gone. Neither check ever touched awarded/maximum marks.
        assert len(items) == 1
        assert {item.reason.value for item in items} == {"low_confidence"}


def test_correct_hands_the_parents_hook_the_upload_and_the_stored_attempt(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The hook keys ``paper_marked`` on the upload: an attempt id would re-send per re-mark."""
    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        student, "_email_parents_of_marked_paper", lambda **kwargs: calls.append(kwargs)
    )
    api, student_id, _ = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]

    resp = api.post("/api/student/correct", json={"paperId": paper_id})
    assert resp.status_code == 200, resp.text
    assert "[DONE]" in resp.text, resp.text

    with pg_sessionmaker() as session:
        attempt_id = session.scalars(select(Attempt.id)).one()
    (call,) = calls
    assert call["upload_id"] == uuid.UUID(paper_id)
    assert call["attempt_id"] == str(attempt_id)
    assert call["student_id"] == student_id


def test_correct_passes_the_resolved_mark_scheme_to_persist_correction(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without this, ``persist_correction``'s ``mark_scheme`` default of

    ``None`` silently applies and no paper ever gets a point ledger — a
    failure with no error, which is why it is pinned here rather than left to
    integration.
    """
    api, _, _ = client

    persist = MagicMock(return_value=uuid.uuid4())
    monkeypatch.setattr(AttemptRepository, "persist_correction", persist)

    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert up.status_code == 200, up.text
    paper_id = up.json()["paperId"]

    resp = api.post("/api/student/correct", json={"paperId": paper_id})
    assert resp.status_code == 200

    assert persist.call_count == 1
    scheme = persist.call_args.kwargs["mark_scheme"]
    assert isinstance(scheme, MarkScheme), "route passed no scheme; ledger would be empty"
    assert scheme == _mcq_scheme(), (
        "route passed a different scheme than resolve_mark_scheme returned"
    )


def test_correct_hands_the_resolver_the_request_deadline_counted_from_route_entry(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scheme fallback must stop in time for the public request: the deadline is the route's
    entry plus ``[gemini] mark_scheme_request_seconds``, an absolute ``time.monotonic()`` value."""
    import time

    api, _, _ = client
    seen: dict[str, object] = {}

    def resolve(*_a: object, **kwargs: object) -> MarkScheme:
        seen.update(kwargs)
        return _mcq_scheme()

    monkeypatch.setattr(student, "resolve_mark_scheme", resolve)
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]
    before = time.monotonic()
    assert api.post("/api/student/correct", json={"paperId": paper_id}).status_code == 200
    after = time.monotonic()

    deadline = seen["request_deadline"]
    assert isinstance(deadline, float)
    window = Settings().gemini.mark_scheme_request_seconds
    assert before + window <= deadline <= after + window


def test_correct_does_not_pass_the_upload_id_as_paper_id(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``payload.paperId`` is an UPLOAD id and must never reach ``attempts.paper_id``."""
    api, _, _ = client

    persist = MagicMock(return_value=uuid.uuid4())
    monkeypatch.setattr(AttemptRepository, "persist_correction", persist)

    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert up.status_code == 200, up.text
    paper_id = up.json()["paperId"]

    resp = api.post("/api/student/correct", json={"paperId": paper_id})
    assert resp.status_code == 200

    assert persist.call_count == 1
    assert "paper_id" not in persist.call_args.kwargs


def test_upload_flow_passes_marking_options_from_settings(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both flags must reach ``grade_paper`` through the student upload/correct flow.

    Mirrors ``test_correct_passes_the_resolved_mark_scheme_to_persist_correction``'s
    arrangement (upload -> correct, assert on a patched call's kwargs), on
    ``student.grade_paper`` instead, with the settings' marking flags on.

    Deliberately does NOT follow the env-var + ``deps.reset_singletons()``
    recipe: the ``client`` fixture overrides FastAPI's ``get_settings``
    dependency directly with a fixed ``settings`` object (see the ``client``
    fixture above), never the real ``lru_cache``d
    ``lemely.web.deps.get_settings()`` -- so an env var and a singleton-cache
    reset have no path to this route's ``settings``. The override is
    swapped for one carrying the flags instead, the same way this file's
    ``client`` fixture itself installs its overrides.
    """
    from lemely.runtime.config import MarkingOptions

    api, _, _ = client
    seen: dict[str, object] = {}
    report = AccuracyReport(
        correction=CorrectionResult(
            metadata=ExamMetadata(
                subject_code="0580",
                session_month="May/June",
                session_year=2024,
                paper_number=2,
                paper_variant=1,
            ),
            questions=[
                CorrectedQuestion(
                    question_id="1",
                    awarded_marks=1,
                    maximum_marks=1,
                    confidence=ConfidenceBand.HIGH,
                    confidence_score=0.99,
                    needs_teacher_review=False,
                    marker_source="deterministic",
                )
            ],
        ),
        weaknesses=WeaknessReport(weak_areas=[]),
        grade_prediction=GradePrediction(
            awarded_marks=1,
            maximum_marks=1,
            percentage=100.0,
            grade="A",
            confidence=ConfidenceBand.HIGH,
        ),
    )

    def _grade(*_a: object, **kwargs: object) -> AccuracyReport:
        seen["options"] = kwargs.get("options")
        seen["scan_path"] = kwargs.get("scan_path")
        return report

    monkeypatch.setattr(student, "grade_paper", _grade)

    settings = cast("FastAPI", api.app).dependency_overrides[get_settings]()
    marking_settings = settings.model_copy(
        update={
            "grading": settings.grading.model_copy(
                update={"equivalence_gate": True, "ecf_substitution": True}
            )
        }
    )
    cast("FastAPI", api.app).dependency_overrides[get_settings] = lambda: marking_settings

    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert up.status_code == 200, up.text
    paper_id = up.json()["paperId"]

    resp = api.post("/api/student/correct", json={"paperId": paper_id})
    assert resp.status_code == 200

    assert seen["options"] == MarkingOptions(equivalence_gate=True, ecf_substitution=True)
    # The scan reaches grade_paper, which rasterises it for adjudication (sub-project C P4).
    assert isinstance(seen["scan_path"], Path)


@pytest.mark.parametrize(
    ("anthropic", "gemini", "detects"), [(True, False, True), (False, True, False)]
)
def test_upload_flow_detects_metadata_only_with_the_scan_metadata_providers_key(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
    anthropic: bool,
    gemini: bool,
    detects: bool,
) -> None:
    """The default scan_metadata model is claude-, so only the Anthropic key enables detection."""
    from pydantic import SecretStr

    api, _, _ = client
    calls: list[object] = []

    class _Detector:
        def __init__(self, _client: object) -> None: ...

        def __call__(self, scan_path: object) -> None:
            calls.append(scan_path)

    def _stop(*_a: object, **_k: object) -> None:
        raise RuntimeError("stop after the detection step")

    monkeypatch.setattr(student, "ScanMetadataExtractor", _Detector)
    monkeypatch.setattr(student, "grade_paper", _stop)

    base = cast("FastAPI", api.app).dependency_overrides[get_settings]()
    keyed = base.model_copy(
        update={
            "anthropic_api_key": SecretStr("k") if anthropic else None,
            "gemini_api_key": SecretStr("k") if gemini else None,
        }
    )
    cast("FastAPI", api.app).dependency_overrides[get_settings] = lambda: keyed

    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert up.status_code == 200, up.text
    api.post("/api/student/correct", json={"paperId": up.json()["paperId"]})

    assert bool(calls) is detects


def test_correct_complete_frame_includes_full_questions(
    client: tuple[TestClient, str, StudentUploadRepository],
) -> None:
    """The `complete` frame's `questions` key mirrors report.correction.questions.

    D2.7 (2): the SSE closure discards the full per-question CorrectionResult
    after computing scalar totals unless it is forwarded explicitly — this is
    the regression test for that forwarding.
    """
    api, _, _ = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]

    resp = api.post("/api/student/correct", json={"paperId": paper_id})
    assert resp.status_code == 200

    complete_frame = next(
        json.loads(frame.removeprefix("data: "))
        for frame in resp.text.split("\n\n")
        if frame.startswith("data:") and '"phase": "complete"' in frame
    )
    questions = complete_frame["questions"]
    assert {q["questionId"] for q in questions} == {"1", "2"}
    assert len(questions) == len(_mcq_scheme().questions)

    by_id = {q["questionId"]: q for q in questions}
    # q1: MCQ answer 'A' matches the extracted 'A' exactly.
    assert by_id["1"]["awardedMarks"] == 1
    assert by_id["1"]["maxMarks"] == 1
    assert "plagiarismFlagged" in by_id["1"]
    assert "matchedPointIds" in by_id["1"]
    assert "confidence" in by_id["1"]
    # q2: extracted answer is blank, so no marks are awarded.
    assert by_id["2"]["awardedMarks"] == 0
    assert "reviewReason" in by_id["2"]


def test_correct_complete_frame_never_shows_a_student_an_integrity_finding(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The live student frame carries no integrity trace, in either form.

    ``lemely/io/integrity.py`` writes "plagiarism (score 0.94)" into the same
    ``" | "``-joined ``review_reason`` as ordinary marking reasons, and
    ``PaperResult`` renders it verbatim as "Needs review: ...". Both the
    booleans and that sentence are teacher-only (QUALITY-BAR.md). Since
    ``3690ccfe`` this screen also renders history rows, so the same guard is
    asserted on both surfaces.
    """
    flagged = CorrectedQuestion(
        question_id="1",
        awarded_marks=1,
        maximum_marks=1,
        confidence=ConfidenceBand.HIGH,
        confidence_score=0.99,
        needs_teacher_review=True,
        marker_source="deterministic",
        review_reason="plagiarism (score 0.94) | low confidence | ai_detection (score 0.88)",
        plagiarism_flagged=True,
    )
    report = AccuracyReport(
        correction=CorrectionResult(
            metadata=ExamMetadata(
                subject_code="0580",
                session_month="May/June",
                session_year=2024,
                paper_number=2,
                paper_variant=1,
            ),
            questions=[flagged],
        ),
        weaknesses=WeaknessReport(weak_areas=[]),
        grade_prediction=GradePrediction(
            awarded_marks=1,
            maximum_marks=1,
            percentage=100.0,
            grade="A",
            confidence=ConfidenceBand.HIGH,
        ),
    )
    monkeypatch.setattr(student, "grade_paper", lambda *a, **k: report)

    api, _, _ = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    resp = api.post("/api/student/correct", json={"paperId": up.json()["paperId"]})
    assert resp.status_code == 200

    complete_frame = next(
        json.loads(frame.removeprefix("data: "))
        for frame in resp.text.split("\n\n")
        if frame.startswith("data:") and '"phase": "complete"' in frame
    )
    [question] = complete_frame["questions"]
    assert question["reviewReason"] == "low confidence"
    assert question["plagiarismFlagged"] is False
    # The pre-F4 "ai_detection (score 0.88)" segment in the input above is
    # deliberate: F4 deleted the detector and the `aiDetectionFlagged` field,
    # but `0037_remove_ai_detection` does not rewrite
    # `teacher_papers.report_json`, so that text can still arrive on a
    # console-graded paper snapshot and `_INTEGRITY_REASON_PREFIXES` still has
    # to strip it. The last assertion below is what pins that.
    # Values only -- the field *name* carries "plagiarism", so a whole-frame
    # substring check would pass on the key alone.
    values = json.dumps([v for v in question.values() if isinstance(v, str)])
    assert "plagiarism" not in values
    assert "ai_detection" not in values


def test_correct_complete_frame_includes_result_header_fields(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `complete` frame carries the same header fields GET /result computes.

    P2.7 step 5: `_result_header_fields` is shared by both paths, so the SSE
    completion frame should carry code/paper/session/boundaryYear/railLeft/
    railFoot/pct computed from the resolved scheme's own metadata
    (0625 paper 2 variant 2, May/June 2020) and the awarded/maximum marks
    (1/2 from the canned extraction: q1 correct, q2 blank).

    Deliberately overrides the `client` fixture's paper-1 (Core) scheme with
    `_mcq_scheme_extended()` (paper 2, Extended): Core is capped at grade C
    and its real ingested thresholds carry no A boundary at all, so
    `rail_foot` would always be `""` on paper 1 -- see
    `lemely.io.grade_boundaries._load`'s docstring on why the fallback map is
    scoped per `(subject_code, paper_number)`. Paper 2 keeps this test's whole
    point -- a real, data-backed "A boundary sat at ..." line -- honest rather
    than replaced with an empty-string assertion.
    """
    monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: _mcq_scheme_extended())
    api, _, _ = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]

    resp = api.post("/api/student/correct", json={"paperId": paper_id})
    assert resp.status_code == 200

    complete_frame = next(
        json.loads(frame.removeprefix("data: "))
        for frame in resp.text.split("\n\n")
        if frame.startswith("data:") and '"phase": "complete"' in frame
    )

    assert complete_frame["code"] == "0625"
    assert complete_frame["paper"] == "Paper 2 - Variant 2"
    assert complete_frame["session"] == "May/June 2020"
    assert complete_frame["boundary_year"] == "2020"
    # awarded=1, maximum=2 (q1 correct, q2 blank) -> 50%.
    assert complete_frame["rail_left"] == 50
    assert complete_frame["pct"] == 50
    assert complete_frame["rail_foot"] == "A boundary sat at 2/2"


@pytest.mark.usefixtures("sandboxed")
def test_a_worker_failure_in_extraction_never_reaches_the_students_error_frame(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The student sees the fixed scan error, never the extraction worker's exception text."""
    from lemely.io import rasterise

    api, _, _ = client
    monkeypatch.setattr(
        student,
        "extract_answers",
        lambda scan_path, *_a, **_k: rasterise.rasterise_scan_to_pages(scan_path),
    )
    monkeypatch.setattr(rasterise, "SCAN_PAGES_TARGET", "tests.sandbox_targets.boom")
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert up.status_code == 200, up.text

    resp = api.post("/api/student/correct", json={"paperId": up.json()["paperId"]})

    assert resp.status_code == 200
    frames = [
        json.loads(frame.removeprefix("data: "))
        for frame in resp.text.split("\n\n")
        if frame.startswith("data: {")
    ]
    assert [f["message"] for f in frames if f["type"] == "error"] == ["Could not render this scan"]
    assert "DISTINCTIVE" not in resp.text


def test_upload_sets_status_and_writes_file(
    client: tuple[TestClient, str, StudentUploadRepository],
    settings: Settings,
) -> None:
    api, student_id, upload_repo = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("mine.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert up.status_code == 200
    paper_id = up.json()["paperId"]

    owned = upload_repo.get_owned_upload(user_id=student_id, upload_id=paper_id)
    assert owned is not None
    assert owned.original_filename == "mine.pdf"
    assert owned.storage_path == f"uploads/{student_id}/{owned.id.hex}/mine.pdf"

    storage_backend = cast("FastAPI", api.app).dependency_overrides[get_storage_backend]()
    assert storage_backend.download(settings.storage.bucket, owned.storage_path) == (
        b"%PDF-1.4 fake"
    )


def test_upload_over_size_cap_is_413(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A scan larger than the cap is rejected with 413, never reaching Storage."""
    monkeypatch.setattr(
        student, "check_upload_cap", lambda data, **_: check_upload_cap(data, max_bytes=8)
    )
    api, _, _ = client
    resp = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"way too many bytes here", "application/pdf")},
    )
    assert resp.status_code == 413


def test_upload_rejects_an_oversized_page_geometry_with_422(
    client: tuple[TestClient, str, StudentUploadRepository],
) -> None:
    import io

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument.new()
    pdf.new_page(14400, 14400)
    buf = io.BytesIO()
    pdf.save(buf)
    pdf.close()
    api, _, _ = client
    resp = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", buf.getvalue(), "application/pdf")},
    )
    assert resp.status_code == 422
    assert "too large to process" in resp.json()["detail"]


def test_upload_rejects_a_content_stream_bomb_with_422(
    client: tuple[TestClient, str, StudentUploadRepository],
) -> None:
    from tests.pdf_fakes import page_bomb_pdf

    api, _, _ = client
    resp = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", page_bomb_pdf(112_000_000), "application/pdf")},
    )
    assert resp.status_code == 422
    assert "drawing" in resp.json()["detail"]


def test_upload_with_a_malformed_page_tree_still_succeeds(
    client: tuple[TestClient, str, StudentUploadRepository],
) -> None:
    """Regression: a PDF that opens but has a page that will not load (a
    broken ``/Kids`` entry) used to crash this route with a 500 (see
    ``tests/test_web_teacher.py``'s route-level counterpart and
    ``tests/test_scan_limits.py``'s unit-level coverage). It must upload
    exactly like any other scan this module cannot fully make sense of --
    extraction handles it later, same as before this task existed."""
    from tests.pdf_fakes import pdf_with_missing_kid_object

    api, _, _ = client
    resp = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", pdf_with_missing_kid_object(), "application/pdf")},
    )
    assert resp.status_code == 200
    assert resp.json()["paperId"]


def test_correct_marks_upload_complete(
    client: tuple[TestClient, str, StudentUploadRepository],
) -> None:
    api, student_id, upload_repo = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]
    api.post("/api/student/correct", json={"paperId": paper_id})

    owned = upload_repo.get_owned_upload(user_id=student_id, upload_id=paper_id)
    assert owned is not None
    # Re-query status directly (get_owned_upload does not carry status).
    with upload_repo._sm() as session:
        from lemely.db.models.attempts import Upload

        row = session.get(Upload, owned.id)
        assert row is not None
        assert row.status == UploadStatus.complete


# ---------------------------------------------------------------------------
# Recovering a run that outlived the browser tab (P6.2, audit M4).
#
# The marking work happens on a background thread that does not stop when the
# client disconnects, so a student who reloads has not lost the marking — only
# the thing reporting on it. These pin the state that makes it findable again.
# ---------------------------------------------------------------------------


def test_correct_writes_processing_before_it_finishes(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The run announces itself as `processing`, not just as a terminal status.

    `UploadStatus.processing` shipped in the first migration and no code path
    ever wrote it, so a paper being marked right now was indistinguishable in
    the database from a scan someone uploaded and abandoned. Asserting the
    terminal status alone (as `test_correct_marks_upload_complete` does) cannot
    see that, because the end state is the same either way.

    Observed from inside the run rather than after it: by the time the response
    is read, the status is `complete`, which is the whole reason the gap went
    unnoticed.
    """
    api, student_id, upload_repo = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]

    seen: list[UploadStatus] = []
    real_extract = student.extract_answers

    def spy(*args: object, **kwargs: object) -> ExtractedAnswers:
        run = upload_repo.get_run(user_id=student_id, upload_id=paper_id)
        assert run is not None
        seen.append(run.status)
        return cast("ExtractedAnswers", real_extract(*args, **kwargs))

    monkeypatch.setattr(student, "extract_answers", spy)
    api.post("/api/student/correct", json={"paperId": paper_id})

    assert seen == [UploadStatus.processing], (
        f"the run must record that it is in flight while it is in flight; saw {seen}"
    )


def test_a_retry_while_the_first_run_is_marking_is_a_409_and_starts_no_second_run(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #296: "Start marking again" after Cloud Run's 300 s cut must not pay twice.

    The first run is held inside the scan read (a stand-in for waiting on the run slot,
    where a student's run sits for minutes); its stream is still open in this test, as a
    run's worker thread outlives a stream the platform cut. The same paper POSTed again
    is refused with a 409 and reads no scan. Once the first run has ended the paper can
    be marked again, so a refusal is never permanent.
    """
    api, student_id, upload_repo = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]

    reads: list[str] = []
    reading = threading.Event()
    finish = threading.Event()

    def held_read(*_args: object, **_kwargs: object) -> ExtractedAnswers:
        reads.append(paper_id)
        reading.set()
        assert finish.wait(30), "the test never let the first run finish"
        return _extracted()

    monkeypatch.setattr(student, "extract_answers", held_read)

    first: list[int] = []
    first_run = threading.Thread(
        target=lambda: first.append(
            api.post("/api/student/correct", json={"paperId": paper_id}).status_code
        )
    )
    first_run.start()
    try:
        assert reading.wait(30), "the first run never reached the scan read"

        retry = api.post("/api/student/correct", json={"paperId": paper_id})

        assert retry.status_code == 409
        assert retry.json()["detail"] == student._ALREADY_MARKING_DETAIL
        assert reads == [paper_id]
        run = upload_repo.get_run(user_id=student_id, upload_id=paper_id)
        assert run is not None and run.status is UploadStatus.processing
    finally:
        finish.set()
        first_run.join(60)
    assert not first_run.is_alive()
    assert first == [200]

    # The first run ended (marked, or failed on this machine's ambient database; either
    # is terminal), so the same paper can be started again.
    run = upload_repo.get_run(user_id=student_id, upload_id=paper_id)
    assert run is not None and run.status is not UploadStatus.processing
    again = api.post("/api/student/correct", json={"paperId": paper_id})
    assert again.status_code == 200
    assert reads == [paper_id, paper_id]


def _take_over(
    sm: sessionmaker[Session], upload_repo: StudentUploadRepository, paper_id: str
) -> datetime:
    """Claim the paper over a run that went quiet for the whole window: the new run's token."""
    from lemely.db.models.attempts import Upload

    upload_id = uuid.UUID(paper_id)
    with sm.begin() as session:
        session.execute(
            sa.update(Upload)
            .where(Upload.id == upload_id)
            .values(
                updated_at=datetime.now(UTC)
                - student.MARKING_RUN_STALE_AFTER
                - timedelta(minutes=1)
            )
        )
    token = upload_repo.claim_run(upload_id, stale_after=student.MARKING_RUN_STALE_AFTER)
    assert token is not None
    return token


def _run_held_until_taken_over(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    *,
    hold_in: Literal["paid_call", "read", "persist", "fail"],
) -> tuple[str, datetime, str]:
    """Run a marking whose claim is taken over while it is held at ``hold_in``.

    Returns ``(paper_id, new run's token, the first run's whole response)``. The run is held
    in the scan read: ``"paid_call"`` then makes a paid call (the guard's site), ``"read"``
    returns its answers and goes on to the next step (which confirms the claim). ``"persist"``
    is held at the store instead, after every confirmation the run makes, so only the
    attempt's own fenced write stands between it and the paper. ``"fail"`` wakes with an
    error of its own, so what stands between it and the paper is the failure handler's write.
    """
    api, _student_id, upload_repo = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]
    reading = threading.Event()
    taken = threading.Event()

    def hold() -> None:
        reading.set()
        assert taken.wait(30), "the test never took the claim over"

    def held_read(*_args: object, **_kwargs: object) -> ExtractedAnswers:
        if hold_in != "persist":
            hold()
        if hold_in == "paid_call":
            run_paid_call_guard()
        if hold_in == "fail":
            raise RuntimeError("the read failed")
        return _extracted()

    real_persist = AttemptRepository.persist_correction

    def held_persist(self: AttemptRepository, *args: Any, **kwargs: Any) -> uuid.UUID:
        hold()
        return real_persist(self, *args, **kwargs)

    monkeypatch.setattr(student, "extract_answers", held_read)
    if hold_in == "persist":
        monkeypatch.setattr(AttemptRepository, "persist_correction", held_persist)
    responses: list[str] = []
    first_run = threading.Thread(
        target=lambda: responses.append(
            api.post("/api/student/correct", json={"paperId": paper_id}).text
        )
    )
    first_run.start()
    try:
        assert reading.wait(30), "the first run never reached the scan read"
        token = _take_over(pg_sessionmaker, upload_repo, paper_id)
    finally:
        taken.set()
        first_run.join(60)
    assert not first_run.is_alive()
    return paper_id, token, responses[0]


def _error_messages(text: str) -> list[str]:
    frames = [
        json.loads(frame.removeprefix("data: "))
        for frame in text.split("\n\n")
        if frame.startswith("data: {")
    ]
    return [f["message"] for f in frames if f["type"] == "error"]


def test_a_run_claimed_over_before_it_stores_its_answers_stores_nothing(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #296: the run that lost its claim cannot store an attempt or end the paper.

    The first run is quiet for the whole window and a retry claims the paper over it. When
    the first run wakes and tries to store its marks, the claim is gone: no attempt, no
    `complete`, no `failed`, no XP or notification. The paper stays the new run's.
    """
    from lemely.db.models.attempts import Upload

    award, notify, alert = MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr(student, "award_xp_safely", award)
    monkeypatch.setattr(student, "notify_safely", notify)
    monkeypatch.setattr(student, "_alert_teachers_and_parents", alert)
    statuses: list[UploadStatus | None] = []
    upload_repo = client[2]
    real_set_status = upload_repo.set_status

    def record_status(
        upload_id: uuid.UUID,
        status: UploadStatus | None,
        token: datetime | None = None,
        **kwargs: Any,
    ) -> bool:
        statuses.append(status)
        return real_set_status(upload_id, status, token, **kwargs)

    monkeypatch.setattr(upload_repo, "set_status", record_status)

    paper_id, token, text = _run_held_until_taken_over(
        client, pg_sessionmaker, monkeypatch, hold_in="persist"
    )

    assert _error_messages(text) == [student._ALREADY_MARKING_DETAIL]
    assert "[DONE]" in text
    with pg_sessionmaker() as session:
        row = session.get(Upload, uuid.UUID(paper_id))
        assert row is not None
        assert (row.status, row.run_started_at) == (UploadStatus.processing, token)
        assert session.scalar(select(sa.func.count()).select_from(Attempt)) == 0
    assert statuses == []
    award.assert_not_called()
    notify.assert_not_called()
    alert.assert_not_called()


@pytest.mark.parametrize("hold_in", ["paid_call", "read"])
def test_a_run_claimed_over_stops_before_it_grades(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    hold_in: Literal["paid_call", "read"],
) -> None:
    """A superseded run never grades (and never pays): the guard or the next step stops it.

    ``paid_call``: the read makes a paid call, where the route's paid-call guard confirms the
    claim. ``read``: the read makes none (a cache hit) and returns, and the confirmation that
    ends the step stops it.
    """
    from lemely.db.models.attempts import Upload

    grade = MagicMock()
    monkeypatch.setattr(student, "grade_paper", grade)

    paper_id, token, text = _run_held_until_taken_over(
        client, pg_sessionmaker, monkeypatch, hold_in=hold_in
    )

    assert _error_messages(text) == [student._ALREADY_MARKING_DETAIL]
    grade.assert_not_called()
    with pg_sessionmaker() as session:
        row = session.get(Upload, uuid.UUID(paper_id))
        assert row is not None
        assert (row.status, row.run_started_at) == (UploadStatus.processing, token)
        assert session.scalar(select(sa.func.count()).select_from(Attempt)) == 0


@pytest.fixture
def stub_grading(monkeypatch: pytest.MonkeyPatch) -> None:
    """Grade to a canned report: the real grader reads reference data from the ambient database."""
    from tests.test_attempt_repo import _report as canned_report

    monkeypatch.setattr("lemely.db.attempt_repo.get_taxonomy", lambda _subject: None)
    monkeypatch.setattr(student, "grade_paper", lambda *_a, **_k: canned_report())
    # The result header reads grade boundaries from the same ambient database.
    header = {
        "code": "0625",
        "paper": "Paper 1",
        "session": "May/June 2020",
        "boundaryYear": 2020,
        "railLeft": "",
        "railFoot": "",
    }
    monkeypatch.setattr(student, "result_header_fields", lambda *_a, **_k: header)


def _metered(
    client: tuple[TestClient, str, StudentUploadRepository],
    sm: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[UsageMeter, uuid.UUID]:
    """Meter the route on the real ledger: a funded student, and the usage hold really taken."""
    api, student_id, _ = client
    seed_catalogue(sm)
    student_uuid = uuid.UUID(student_id)
    give(sm, student_uuid, units=1000)
    meter = enforcing_meter(sm)
    cast("FastAPI", api.app).dependency_overrides[get_usage_meter] = lambda: meter
    return meter, student_uuid


def _upload_scan(api: TestClient) -> str:
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    return str(up.json()["paperId"])


def _upload_status(sm: sessionmaker[Session], paper_id: str) -> UploadStatus:
    from lemely.db.models.attempts import Upload

    with sm() as session:
        row = session.get(Upload, uuid.UUID(paper_id))
        assert row is not None
        return row.status


@pytest.mark.usefixtures("stub_grading")
def test_a_marked_paper_settles_exactly_one_hold_on_the_real_ledger(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lemely.io.llm.cost_meter import record_llm_cost

    api, _student_id, _ = client
    _meter, student_uuid = _metered(client, pg_sessionmaker, monkeypatch)

    def read(*_args: object, **_kwargs: object) -> ExtractedAnswers:
        record_llm_cost(Decimal("0.020"))
        return _extracted()

    monkeypatch.setattr(student, "extract_answers", read)
    paper_id = _upload_scan(api)

    text = api.post("/api/student/correct", json={"paperId": paper_id}).text

    assert _error_messages(text) == []
    assert _upload_status(pg_sessionmaker, paper_id) is UploadStatus.complete
    (job,) = jobs_for(pg_sessionmaker, student_uuid)
    assert job.status is UsageJobStatus.settled
    assert job.charged > 0


@pytest.mark.usefixtures("stub_grading")
def test_something_raising_after_the_attempt_is_stored_leaves_the_paper_complete_and_settled_once(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #296 review I1: the failure handler must not undo a paper that was stored and charged.

    The attempt, ``complete`` and the settlement are one commit. A raise after it (here the
    result header) used to flip the paper to ``failed``, which a retry may claim, so the
    student paid again; and the stream carried the raw exception text.
    """
    api, _student_id, _ = client
    _meter, student_uuid = _metered(client, pg_sessionmaker, monkeypatch)

    def boom(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("internal detail db-host.internal")

    monkeypatch.setattr(student, "result_header_fields", boom)
    paper_id = _upload_scan(api)

    text = api.post("/api/student/correct", json={"paperId": paper_id}).text

    assert _upload_status(pg_sessionmaker, paper_id) is UploadStatus.complete
    with pg_sessionmaker() as session:
        assert session.scalar(select(sa.func.count()).select_from(Attempt)) == 1
    (job,) = jobs_for(pg_sessionmaker, student_uuid)
    assert job.status is UsageJobStatus.settled
    assert _error_messages(text) == [student._MARKED_NOT_SHOWN_DETAIL]
    assert "db-host.internal" not in text


@pytest.mark.usefixtures("stub_grading")
@pytest.mark.parametrize("hold_in", ["persist", "fail"])
def test_a_run_claimed_over_gives_back_its_own_hold_and_never_settles_it(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    hold_in: Literal["persist", "fail"],
) -> None:
    """Every request reserves its own hold, so a superseded run's hold is not the new run's.

    ``persist``: the run is taken over before it stores its marks. ``fail``: it wakes with an
    error of its own and its failure write finds the claim gone. Either way its hold is released
    (not settled, not left open for the sweeper) and the paper stays the new run's.
    """
    _meter, student_uuid = _metered(client, pg_sessionmaker, monkeypatch)

    paper_id, token, _text = _run_held_until_taken_over(
        client, pg_sessionmaker, monkeypatch, hold_in=hold_in
    )

    (job,) = jobs_for(pg_sessionmaker, student_uuid)
    assert (job.status, job.charged) == (UsageJobStatus.released, 0)
    assert _upload_status(pg_sessionmaker, paper_id) is UploadStatus.processing


@pytest.mark.usefixtures("stub_grading")
def test_a_refused_retry_leaves_only_the_first_runs_hold_on_the_real_ledger(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api, _student_id, _ = client
    _meter, student_uuid = _metered(client, pg_sessionmaker, monkeypatch)
    reading = threading.Event()
    finish = threading.Event()

    def held_read(*_args: object, **_kwargs: object) -> ExtractedAnswers:
        reading.set()
        assert finish.wait(30), "the test never let the first run finish"
        return _extracted()

    monkeypatch.setattr(student, "extract_answers", held_read)
    paper_id = _upload_scan(api)
    first_run = threading.Thread(
        target=lambda: api.post("/api/student/correct", json={"paperId": paper_id})
    )
    first_run.start()
    try:
        assert reading.wait(30), "the first run never reached the scan read"
        retry = api.post("/api/student/correct", json={"paperId": paper_id})
        assert retry.status_code == 409
        # The refusal held nothing that is still open: the one hold is the running run's.
        (job,) = jobs_for(pg_sessionmaker, student_uuid)
        assert job.status is UsageJobStatus.open
    finally:
        finish.set()
        first_run.join(60)
    assert not first_run.is_alive()
    (job,) = jobs_for(pg_sessionmaker, student_uuid)
    assert job.status is UsageJobStatus.settled


@pytest.mark.usefixtures("stub_grading")
def test_an_unexpected_failure_shows_no_internal_details_and_releases_the_hold(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api, _student_id, _ = client
    _meter, student_uuid = _metered(client, pg_sessionmaker, monkeypatch)

    def fail(*_args: object, **_kwargs: object) -> ExtractedAnswers:
        raise RuntimeError("internal db-host.internal secret detail")

    monkeypatch.setattr(student, "extract_answers", fail)
    paper_id = _upload_scan(api)
    text = api.post("/api/student/correct", json={"paperId": paper_id}).text

    assert _error_messages(text) == [student.MARKING_FAILED_MESSAGE]
    assert "db-host.internal" not in text
    assert _upload_status(pg_sessionmaker, paper_id) is UploadStatus.failed
    (job,) = jobs_for(pg_sessionmaker, student_uuid)
    assert (job.status, job.charged) == (UsageJobStatus.released, 0)


@pytest.mark.usefixtures("stub_grading")
def test_the_claim_check_is_retried_once_on_a_transient_database_error(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api, _student_id, upload_repo = client
    real_confirm = upload_repo.confirm_run
    calls: list[int] = []

    def blip_once(upload_id: uuid.UUID, token: datetime) -> bool:
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError("SELECT", {}, Exception("connection reset"))
        return real_confirm(upload_id, token)

    monkeypatch.setattr(upload_repo, "confirm_run", blip_once)
    paper_id = _upload_scan(api)

    text = api.post("/api/student/correct", json={"paperId": paper_id}).text

    assert _error_messages(text) == []
    assert _upload_status(pg_sessionmaker, paper_id) is UploadStatus.complete
    assert len(calls) > 1


@pytest.mark.usefixtures("stub_grading")
def test_a_claim_check_that_fails_twice_ends_the_run_with_a_plain_sentence(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nothing of the check, the database or the driver reaches the student; the hold is freed."""
    api, _student_id, upload_repo = client
    _meter, student_uuid = _metered(client, pg_sessionmaker, monkeypatch)

    def down(_upload_id: uuid.UUID, _token: datetime) -> bool:
        raise OperationalError("SELECT uploads", {}, Exception("connect db-host.internal failed"))

    monkeypatch.setattr(upload_repo, "confirm_run", down)
    paper_id = _upload_scan(api)

    text = api.post("/api/student/correct", json={"paperId": paper_id}).text

    assert _error_messages(text) == [student._RUN_INTERRUPTED_DETAIL]
    assert "db-host.internal" not in text and "SELECT" not in text
    assert "paid model call" not in text
    assert _upload_status(pg_sessionmaker, paper_id) is UploadStatus.failed


@pytest.mark.usefixtures("stub_grading")
def test_a_stop_during_scan_detection_is_not_swallowed_as_a_warning(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run-stopping error is never a per-call failure: no warning, no marks, a plain sentence."""
    from pydantic import SecretStr

    from lemely.runtime.errors import PaidCallGuardError

    api, _student_id, _ = client
    grade = MagicMock()

    class _Detector:
        def __init__(self, _client: object) -> None: ...

        def __call__(self, _scan_path: object) -> None:
            raise PaidCallGuardError("The check before a paid model call failed")

    monkeypatch.setattr(student, "ScanMetadataExtractor", _Detector)
    monkeypatch.setattr(student, "grade_paper", grade)
    base = cast("FastAPI", api.app).dependency_overrides[get_settings]()
    keyed = base.model_copy(update={"anthropic_api_key": SecretStr("k")})
    cast("FastAPI", api.app).dependency_overrides[get_settings] = lambda: keyed
    paper_id = _upload_scan(api)

    text = api.post("/api/student/correct", json={"paperId": paper_id}).text

    grade.assert_not_called()
    assert _error_messages(text) == [student._RUN_INTERRUPTED_DETAIL]
    assert "Could not detect scan metadata" not in text
    assert "paid model call" not in text
    assert _upload_status(pg_sessionmaker, paper_id) is UploadStatus.failed


def test_active_upload_is_null_when_nothing_is_running(
    client: tuple[TestClient, str, StudentUploadRepository],
) -> None:
    """Nothing running is the ordinary answer, and it is `null`, not a 404."""
    api, _, _ = client
    api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    resp = api.get("/api/student/uploads/active")
    assert resp.status_code == 200
    assert resp.json() is None, (
        "an upload that was stored and never marked is not a run in flight. "
        "Counting `pending` here is what made the platform console's "
        "'uploads in flight' figure grow forever."
    )


def test_active_upload_finds_a_run_in_flight(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A reload during marking can find the paper it lost."""
    api, _, _ = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("mine.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]

    found: list[dict[str, object]] = []
    real_extract = student.extract_answers

    def spy(*args: object, **kwargs: object) -> ExtractedAnswers:
        # Mid-run: exactly the moment a student's reload would land.
        found.append(api.get("/api/student/uploads/active").json())
        return cast("ExtractedAnswers", real_extract(*args, **kwargs))

    monkeypatch.setattr(student, "extract_answers", spy)
    api.post("/api/student/correct", json={"paperId": paper_id})

    assert len(found) == 1
    active = found[0]
    assert active is not None
    assert active["paperId"] == paper_id
    assert active["status"] == "processing"
    assert active["filename"] == "mine.pdf"
    assert active["stale"] is False
    assert active["startedAt"] is not None

    # And it stops naming the paper the moment the run ends, which is why the
    # client polls the paper rather than this endpoint.
    assert api.get("/api/student/uploads/active").json() is None


def test_upload_run_reports_the_terminal_status_a_poller_needs(
    client: tuple[TestClient, str, StudentUploadRepository],
) -> None:
    """Polling the paper ends on a status that says which way it went."""
    api, _, _ = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]

    before = api.get(f"/api/student/uploads/{paper_id}")
    assert before.status_code == 200
    assert before.json()["status"] == "pending"
    # `startedAt` is the row's updated_at, which means "marking began" only
    # while processing. It must not be offered for any other status.
    assert before.json()["startedAt"] is None

    api.post("/api/student/correct", json={"paperId": paper_id})

    after = api.get(f"/api/student/uploads/{paper_id}")
    assert after.json()["status"] == "complete"
    assert after.json()["stale"] is False


def test_a_run_older_than_the_bound_reports_stale(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """A `processing` row nobody will ever finish stops claiming to be marking.

    The only way a row stays `processing` is a process that died holding it, and
    no code will come back to correct it. Past the bound the screen must stop
    promising a result; `stale` is what tells it to.
    """
    from lemely.db.models.attempts import Upload

    api, student_id, upload_repo = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]

    stale_moment = datetime.now(UTC) - student.MARKING_RUN_STALE_AFTER - timedelta(minutes=1)
    with pg_sessionmaker.begin() as session:
        row = session.get(Upload, uuid.UUID(paper_id))
        assert row is not None
        row.status = UploadStatus.processing
        row.updated_at = stale_moment

    body = api.get(f"/api/student/uploads/{paper_id}").json()
    assert body["status"] == "processing"
    assert body["stale"] is True

    # Still the active run: stale means "stop promising", not "hide it". A
    # student whose paper died deserves to be told, not to find an empty screen.
    assert api.get("/api/student/uploads/active").json()["paperId"] == paper_id

    # And a failure is never stale — it is finished, with a reported reason.
    upload_repo.set_status(uuid.UUID(paper_id), UploadStatus.failed)
    failed = api.get(f"/api/student/uploads/{paper_id}").json()
    assert failed["status"] == "failed"
    assert failed["stale"] is False


def test_a_live_run_past_the_window_is_neither_reported_stale_nor_claimable(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """Issue #296: the card and the claim measure silence, not how long ago the run began.

    A run that keeps confirming its claim can legitimately outlive the window (it waited a
    long time for the one marking slot). Its card must not say "stopped, start again" while
    a retry is refused with a 409, so both read the last confirmation. Once the run has
    been silent for the whole window, both say it was lost.
    """
    from lemely.db.models.attempts import Upload

    api, _student_id, upload_repo = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]
    upload_id = uuid.UUID(paper_id)
    claimed_long_ago = datetime.now(UTC) - 3 * student.MARKING_RUN_STALE_AFTER

    def last_confirmed(age: timedelta) -> None:
        with pg_sessionmaker.begin() as session:
            session.execute(
                sa.update(Upload)
                .where(Upload.id == upload_id)
                .values(
                    status=UploadStatus.processing,
                    run_started_at=claimed_long_ago,
                    updated_at=datetime.now(UTC) - age,
                )
            )

    last_confirmed(timedelta(minutes=1))
    live = api.get(f"/api/student/uploads/{paper_id}").json()
    assert (live["status"], live["stale"]) == ("processing", False)
    assert upload_repo.claim_run(upload_id, stale_after=student.MARKING_RUN_STALE_AFTER) is None

    last_confirmed(student.MARKING_RUN_STALE_AFTER + timedelta(minutes=1))
    lost = api.get(f"/api/student/uploads/{paper_id}").json()
    assert (lost["status"], lost["stale"]) == ("processing", True)
    assert upload_repo.claim_run(upload_id, stale_after=student.MARKING_RUN_STALE_AFTER) is not None


def test_a_run_confirms_its_claim_after_each_processing_step(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Issue #296: a step that makes no paid call still keeps the row fresh.

    The paid-call guard confirms the claim before each billed request, but a step answered
    from a cache, or one that is the extraction worker's own time, makes none. The route
    confirms between steps as well, so the longest a healthy run is silent is one step's
    own work (the window is sized to that, see ``tests/test_marking_run_window.py``).
    """
    api, _student_id, upload_repo = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]
    events: list[str] = []
    real_require_run = upload_repo.require_run
    real_grade = student.grade_paper

    def confirm(upload_id: uuid.UUID, token: datetime) -> None:
        events.append("confirm")
        real_require_run(upload_id, token)

    def scheme(*_args: object, **_kwargs: object) -> MarkScheme:
        events.append("scheme")
        return _mcq_scheme()

    def read(*_args: object, **_kwargs: object) -> ExtractedAnswers:
        events.append("extract")
        return _extracted()

    def grade(*args: Any, **kwargs: Any) -> Any:
        events.append("grade")
        return real_grade(*args, **kwargs)

    monkeypatch.setattr(upload_repo, "require_run", confirm)
    monkeypatch.setattr(student, "resolve_mark_scheme", scheme)
    monkeypatch.setattr(student, "extract_answers", read)
    monkeypatch.setattr(student, "grade_paper", grade)

    assert api.post("/api/student/correct", json={"paperId": paper_id}).status_code == 200

    steps = ["scheme", "extract", "grade"]
    assert [e for e in events if e != "confirm"] == steps
    bounds = [0, *(events.index(step) for step in steps), len(events)]
    confirms = [events[a:b].count("confirm") for a, b in itertools.pairwise(bounds)]
    # Before the scheme, after it, after the read, and after grading (before the answers are
    # stored): at least one confirmation in each.
    assert all(n >= 1 for n in confirms), f"confirmations around the steps: {confirms}; {events}"


def test_foreign_and_unknown_runs_are_404(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    """Same uniform 404 as `/correct`: no ownership oracle on the read path."""
    api, _, upload_repo = client
    other_id = _seed_user(pg_sessionmaker, Role.student)
    foreign = upload_repo.create_upload(
        user_id=other_id,
        storage_path=str(tmp_path / "other.pdf"),
        original_filename="other.pdf",
        content_type="application/pdf",
        byte_size=10,
    )
    assert api.get(f"/api/student/uploads/{foreign}").status_code == 404
    assert api.get(f"/api/student/uploads/{uuid.uuid4()}").status_code == 404
    assert api.get("/api/student/uploads/not-a-uuid").status_code == 404


def test_another_students_run_is_not_my_active_run(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    """`/uploads/active` is scoped to the caller, not to the platform."""
    from lemely.db.models.attempts import Upload

    api, _, upload_repo = client
    other_id = _seed_user(pg_sessionmaker, Role.student)
    foreign = upload_repo.create_upload(
        user_id=other_id,
        storage_path=str(tmp_path / "other.pdf"),
        original_filename="other.pdf",
        content_type="application/pdf",
        byte_size=10,
    )
    with pg_sessionmaker.begin() as session:
        row = session.get(Upload, foreign)
        assert row is not None
        row.status = UploadStatus.processing

    assert api.get("/api/student/uploads/active").json() is None


def test_unknown_paper_id_is_404(
    client: tuple[TestClient, str, StudentUploadRepository],
) -> None:
    api, _, _ = client
    resp = api.post("/api/student/correct", json={"paperId": str(uuid.uuid4())})
    assert resp.status_code == 404


def test_malformed_paper_id_is_404(
    client: tuple[TestClient, str, StudentUploadRepository],
) -> None:
    api, _, _ = client
    resp = api.post("/api/student/correct", json={"paperId": "not-a-uuid"})
    assert resp.status_code == 404


def test_foreign_paper_id_is_404(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    api, _, upload_repo = client
    # An upload owned by a DIFFERENT student.
    other_id = _seed_user(pg_sessionmaker, Role.student)
    foreign = upload_repo.create_upload(
        user_id=other_id,
        storage_path=str(tmp_path / "other.pdf"),
        original_filename="other.pdf",
        content_type="application/pdf",
        byte_size=10,
    )
    resp = api.post("/api/student/correct", json={"paperId": str(foreign)})
    assert resp.status_code == 404


def test_teacher_role_forbidden(
    settings: Settings,
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_gemini_client] = lambda: MagicMock(spec=GeminiClient)
    app.dependency_overrides[get_attempt_repo] = lambda: AttemptRepository(pg_sessionmaker)
    app.dependency_overrides[get_student_upload_repo] = lambda: StudentUploadRepository(
        pg_sessionmaker
    )
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(uuid.uuid4()), role="teacher"
    )
    api = TestClient(app)

    correct = api.post("/api/student/correct", json={"paperId": str(uuid.uuid4())})
    assert correct.status_code == 403
    upload = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert upload.status_code == 403
    app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# resolve_mark_scheme (spec §4.3) — the shared resolver both portals call.
#
# These call the function directly (no HTTP client): the ``client`` fixture
# above monkeypatches ``resolve_mark_scheme`` away entirely so the SSE tests
# above stay deterministic and offline, which means those tests prove nothing
# about the resolver itself. These do.
# ---------------------------------------------------------------------------

_REAL_SCHEME_PDF = Path("Sources/Physics/MarkingSchemes/0625_m20_ms_12.pdf")
"""A real, deterministically-parseable CAIE scheme (0625 Physics, paper 1
variant 2, Feb/Mar 2020) — used below as the sibling PDF, deliberately a
*different* paper identity from the corpus row the same test seeds, so a
resolver that read from the wrong source would return the wrong paper."""


def test_resolver_prefers_sibling_then_corpus(
    tmp_path: Path,
    corpus_repo: SchemeCorpusRepository,
    settings: Settings,
    gemini_client: MagicMock,
) -> None:
    corpus_repo.store(_scheme(), provenance="t")
    meta = ExamMetadata(
        subject_code="0625",
        paper_number=1,
        paper_variant=1,
        session_month="May/June",
        session_year=2023,
    )
    resolved = resolve_mark_scheme(None, corpus_repo, settings, gemini_client, metadata=meta)
    assert resolved is not None
    assert resolve_mark_scheme(None, corpus_repo, settings, gemini_client, metadata=None) is None


def test_resolver_sibling_wins_over_a_matching_corpus_scheme(
    tmp_path: Path,
    corpus_repo: SchemeCorpusRepository,
    settings: Settings,
    gemini_client: MagicMock,
) -> None:
    """A sibling scheme always wins, even when the corpus holds one for the exact same paper.

    Getting the preference order backwards would silently grade a student's
    work against a different scheme than the one they (or their teacher)
    actually attached — the wrong-scheme risk the resolver exists to avoid.
    """
    corpus_repo.store(_scheme(paper=1, variant=1, month="May/June", year=2023), provenance="t")
    meta = ExamMetadata(
        subject_code="0625",
        paper_number=1,
        paper_variant=1,
        session_month="May/June",
        session_year=2023,
    )

    sibling = tmp_path / "mark_scheme.pdf"
    sibling.write_bytes(_REAL_SCHEME_PDF.read_bytes())

    resolved = resolve_mark_scheme(sibling, corpus_repo, settings, gemini_client, metadata=meta)
    assert resolved is not None
    # The sibling is a real, *different* paper (variant 2, 40 marks, 40
    # questions) from the corpus row stored above (variant 1, 4 marks, 2
    # questions). If the corpus had won instead of the sibling, these would
    # read the corpus row's numbers instead.
    assert resolved.metadata.paper_variant == 2
    assert resolved.metadata.maximum_mark == 40
    assert len(resolved.questions) == 40


def test_resolver_corpus_near_miss_returns_none_not_a_different_papers_scheme(
    corpus_repo: SchemeCorpusRepository,
    settings: Settings,
    gemini_client: MagicMock,
) -> None:
    """A detected paper the corpus does not hold must resolve to ``None``.

    The corpus has a scheme for paper 1; the caller detected paper 2. A
    resolver that fell back to "closest match" here would silently mark a
    student's paper-2 work against paper 1's scheme.
    """
    corpus_repo.store(_scheme(paper=1, variant=1), provenance="t")
    near_miss = ExamMetadata(
        subject_code="0625",
        paper_number=2,
        paper_variant=1,
        session_month="May/June",
        session_year=2023,
    )
    assert (
        resolve_mark_scheme(None, corpus_repo, settings, gemini_client, metadata=near_miss) is None
    )


# The sibling scheme's deterministic parse runs in the extraction worker (#260).


@pytest.fixture
def _forget_last_outcome(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clear the extraction worker's ``last_outcome``, which outlives a worker
    shutdown, so an assertion on it reads this test's call and no earlier one."""
    monkeypatch.setattr(sandbox.EXTRACTION_WORKER, "last_outcome", None)


@pytest.mark.usefixtures("sandboxed", "_forget_last_outcome")
def test_resolver_parses_a_sibling_scheme_in_the_worker(
    tmp_path: Path,
    corpus_repo: SchemeCorpusRepository,
    settings: Settings,
    gemini_client: MagicMock,
) -> None:
    """A scheme attached alongside a scan is parsed in the extraction worker's
    child, and a scheme it can read never reaches Gemini."""
    sibling = tmp_path / "mark_scheme.pdf"
    sibling.write_bytes(synthetic_theory_scheme_pdf(questions=2, parts=2))

    resolved = resolve_mark_scheme(sibling, corpus_repo, settings, gemini_client, metadata=None)

    assert resolved is not None
    assert (resolved.metadata.subject_code, resolved.metadata.paper_number) == ("0625", 4)
    assert (resolved.metadata.maximum_mark, len(resolved.questions)) == (8, 2)
    assert sandbox.EXTRACTION_WORKER.last_outcome == "ok"
    gemini_client.generate_structured.assert_not_called()


@pytest.mark.usefixtures("sandboxed", "_forget_last_outcome")
def test_resolver_hands_a_sibling_the_parser_refuses_to_the_fin4_fallback_when_on(
    tmp_path: Path,
    corpus_repo: SchemeCorpusRepository,
    settings: Settings,
    gemini_client: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The parser's ``ParseError`` crosses the worker intact, so with the fallback switched on
    the chain hands a scheme det cannot read to the fin4 parse (never the native-PDF route)."""
    sibling = tmp_path / "mark_scheme.pdf"
    sibling.write_bytes(synthetic_theory_scheme_pdf(maximum_mark_on_cover=False))
    from_fin4 = _scheme(paper=4)
    handed: list[Path] = []

    class FakeFin4:
        def __init__(self, client: object, cfg: object, *, request_deadline: float | None) -> None:
            assert client is gemini_client
            assert request_deadline == 42.0

        def __call__(self, path: Path) -> MarkScheme:
            handed.append(path)
            return from_fin4

    monkeypatch.setattr(student, "Fin4MarkSchemeParser", FakeFin4)
    on = settings.model_copy(
        update={"gemini": settings.gemini.model_copy(update={"mark_scheme_fallback_enabled": True})}
    )

    resolved = resolve_mark_scheme(
        sibling, corpus_repo, on, gemini_client, metadata=None, request_deadline=42.0
    )

    assert resolved is from_fin4
    assert sandbox.EXTRACTION_WORKER.last_outcome == "rejected"
    assert handed == [sibling]
    gemini_client.generate_structured.assert_not_called()


@pytest.mark.usefixtures("sandboxed", "_forget_last_outcome")
def test_resolver_with_the_fallback_off_fails_with_the_fixed_error_and_no_model_call(
    tmp_path: Path,
    corpus_repo: SchemeCorpusRepository,
    settings: Settings,
    gemini_client: MagicMock,
) -> None:
    """The default: a scheme det refuses ends as the readable failure, and nothing is sent."""
    sibling = tmp_path / "mark_scheme.pdf"
    sibling.write_bytes(synthetic_theory_scheme_pdf(maximum_mark_on_cover=False))
    assert settings.gemini.mark_scheme_fallback_enabled is False

    with pytest.raises(SchemeReadFailedError) as caught:
        resolve_mark_scheme(sibling, corpus_repo, settings, gemini_client, metadata=None)

    assert str(caught.value) == "Could not read this mark scheme"
    assert type(caught.value.__cause__).__name__ == "ParseError"
    assert sandbox.EXTRACTION_WORKER.last_outcome == "rejected"
    gemini_client.generate_structured.assert_not_called()
    gemini_client.complete_mark_scheme.assert_not_called()


@pytest.mark.usefixtures("sandboxed", "_forget_last_outcome")
def test_resolver_worker_failure_is_a_fixed_error_that_never_reaches_gemini(
    tmp_path: Path,
    corpus_repo: SchemeCorpusRepository,
    settings: Settings,
    gemini_client: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both grading flows show a failure's text to the user. A worker failure
    becomes :class:`SchemeReadFailedError`, whose text is fixed; the cause
    goes to the log. It is not a ``ParseError``, so a file that broke the
    worker is never sent on to Gemini."""
    monkeypatch.setattr(scheme_parse, "SCHEME_PARSE_TARGET", "tests.sandbox_targets.boom")
    sibling = tmp_path / "mark_scheme.pdf"
    sibling.write_bytes(synthetic_theory_scheme_pdf())

    with (
        structlog.testing.capture_logs() as logs,
        pytest.raises(SchemeReadFailedError) as caught,
    ):
        resolve_mark_scheme(sibling, corpus_repo, settings, gemini_client, metadata=None)

    assert str(caught.value) == "Could not read this mark scheme"
    assert "DISTINCTIVE-RENDERER-TEXT" in str(caught.value.__cause__)
    (failed,) = [e for e in logs if e["event"] == "scheme_parse_failed"]
    assert failed["reason"] == "error"
    assert "DISTINCTIVE-RENDERER-TEXT" in failed["error"]
    gemini_client.generate_structured.assert_not_called()


def test_correct_complete_frame_carries_question_result_ids(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """The self-review surface (spec 2026-09-17) is addressed by
    ``question_results.id``; the live result must carry it per question."""
    api, _, _ = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]
    resp = api.post("/api/student/correct", json={"paperId": paper_id})
    assert resp.status_code == 200

    complete_frame = next(
        json.loads(frame.removeprefix("data: "))
        for frame in resp.text.split("\n\n")
        if frame.startswith("data:") and '"phase": "complete"' in frame
    )
    with pg_sessionmaker() as session:
        rows = session.execute(
            select(QuestionResult.question_id, QuestionResult.id).where(
                QuestionResult.attempt_id == uuid.UUID(complete_frame["attempt_id"])
            )
        ).all()
    expected = {question_id: str(row_id) for question_id, row_id in rows}
    assert {q["questionId"]: q["questionResultId"] for q in complete_frame["questions"]} == expected


def test_correct_complete_frame_names_no_awarded_mark_point(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The live frame carries ``questionResultId`` — so it must not carry the verdict.

    ``matchedPointIds`` is the set of point ids the marker awarded, and
    ``QuestionResultPoint.awarded`` is derived from exactly that list
    (``lemely/db/question_points.py``). The same frame is what
    ``CorrectPaper`` parks in ``location.state`` and what supplies the id the
    self-review panel renders on, so shipping both puts the answer and the
    question on one screen: a student could read the awarded points out of the
    Network tab before committing to a self-mark. A teacher surface still gets
    the field — this is gated on ``for_student``, not deleted.
    """
    marked = CorrectedQuestion(
        question_id="1",
        awarded_marks=1,
        maximum_marks=3,
        confidence=ConfidenceBand.LOW,
        confidence_score=0.55,
        needs_teacher_review=True,
        marker_source="ai",
        matched_point_ids=["p_method"],
    )
    report = AccuracyReport(
        correction=CorrectionResult(
            metadata=ExamMetadata(
                subject_code="0580",
                session_month="May/June",
                session_year=2024,
                paper_number=2,
                paper_variant=1,
            ),
            questions=[marked],
        ),
        weaknesses=WeaknessReport(weak_areas=[]),
        grade_prediction=GradePrediction(
            awarded_marks=1,
            maximum_marks=3,
            percentage=33.33,
            grade="E",
            confidence=ConfidenceBand.LOW,
        ),
    )
    monkeypatch.setattr(student, "grade_paper", lambda *a, **k: report)

    api, _, _ = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    resp = api.post("/api/student/correct", json={"paperId": up.json()["paperId"]})
    assert resp.status_code == 200

    complete_frame = next(
        json.loads(frame.removeprefix("data: "))
        for frame in resp.text.split("\n\n")
        if frame.startswith("data:") and '"phase": "complete"' in frame
    )
    [question] = complete_frame["questions"]
    assert question["matchedPointIds"] is None
    # The whole frame, not just that key: a point id reaching the student under
    # any other name is the same reveal.
    assert "p_method" not in json.dumps(complete_frame)


# ---------------------------------------------------------------------------
# A paper deleted while it was being marked (paper deletion, Task 5a).
# ---------------------------------------------------------------------------


def test_a_paper_deleted_mid_marking_ends_the_run_without_persisting(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The student deletes the paper after the ownership check, before persist.

    The second run is a re-mark of an already-marked scan, the realistic shape:
    the student deletes the first result while the re-mark is in Gemini. The
    run must end on the ordinary error frame with generic copy, write no
    attempt, leave the deleted upload's status alone, and award nothing.
    """
    api, student_id, upload_repo = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]
    first = api.post("/api/student/correct", json={"paperId": paper_id})
    assert '"phase": "complete"' in first.text
    with pg_sessionmaker() as session:
        (first_attempt,) = session.scalars(select(Attempt.id)).all()

    real_extract = student.extract_answers

    def delete_mid_marking(*args: object, **kwargs: object) -> ExtractedAnswers:
        PaperDeletionService(pg_sessionmaker).delete(student_id, str(first_attempt))
        return cast("ExtractedAnswers", real_extract(*args, **kwargs))

    statuses: list[UploadStatus] = []
    real_set_status = upload_repo.set_status

    def record_status(
        upload_id: uuid.UUID,
        status: UploadStatus | None,
        token: datetime | None = None,
        **kwargs: Any,
    ) -> bool:
        statuses.append(status)
        return real_set_status(upload_id, status, token, **kwargs)

    award, notify, alert = MagicMock(), MagicMock(), MagicMock()
    monkeypatch.setattr(student, "extract_answers", delete_mid_marking)
    monkeypatch.setattr(upload_repo, "set_status", record_status)
    monkeypatch.setattr(student, "award_xp_safely", award)
    monkeypatch.setattr(student, "notify_safely", notify)
    monkeypatch.setattr(student, "_alert_teachers_and_parents", alert)

    resp = api.post("/api/student/correct", json={"paperId": paper_id})

    assert resp.status_code == 200
    frames = [
        json.loads(frame.removeprefix("data: "))
        for frame in resp.text.split("\n\n")
        if frame.startswith("data: {")
    ]
    errors = [f for f in frames if f["type"] == "error"]
    assert [e["message"] for e in errors] == ["This paper was deleted while it was being marked."]
    assert not any(f.get("phase") == "complete" for f in frames)
    assert "[DONE]" in resp.text
    assert "integrity" not in resp.text.lower()

    with pg_sessionmaker() as session:
        attempts = session.scalars(
            select(Attempt).execution_options(**{INCLUDE_DELETED: True})
        ).all()
    assert [a.id for a in attempts] == [first_attempt]
    assert attempts[0].deleted_at is not None
    # `processing` was written by the claim, before the stream opened and so before the
    # delete. The run ends without writing any status to the deleted paper (`None`): it
    # only gives its hold back.
    assert statuses == [None]
    award.assert_not_called()
    notify.assert_not_called()
    alert.assert_not_called()


def test_a_paper_deleted_mid_marking_is_not_a_run_in_flight_once_restored(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A delete mid-run leaves a terminal status, so a restore shows no ghost run.

    Nothing after the delete writes the upload's status: the refused persist
    skips ``set_status``, and ``set_status`` cannot see a deleted row. Unless the
    delete ends ``processing`` itself, the restored paper reads as marking for
    the staleness bound and shadows a real run.
    """
    from lemely.db.models.attempts import Upload

    api, student_id, _ = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]
    first = api.post("/api/student/correct", json={"paperId": paper_id})
    assert '"phase": "complete"' in first.text
    with pg_sessionmaker() as session:
        (first_attempt,) = session.scalars(select(Attempt.id)).all()

    real_extract = student.extract_answers

    def delete_mid_marking(*args: object, **kwargs: object) -> ExtractedAnswers:
        PaperDeletionService(pg_sessionmaker).delete(student_id, str(first_attempt))
        return cast("ExtractedAnswers", real_extract(*args, **kwargs))

    monkeypatch.setattr(student, "extract_answers", delete_mid_marking)
    api.post("/api/student/correct", json={"paperId": paper_id})

    with pg_sessionmaker() as session:
        status = session.scalars(
            select(Upload.status)
            .where(Upload.id == uuid.UUID(paper_id))
            .execution_options(**{INCLUDE_DELETED: True})
        ).one()
    assert status is UploadStatus.complete

    PaperDeletionService(pg_sessionmaker).restore(student_id, str(first_attempt))

    assert api.get("/api/student/uploads/active").json() is None
    assert api.get(f"/api/student/uploads/{paper_id}").json()["status"] == "complete"


def test_set_status_leaves_a_deleted_upload_alone(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    """``set_status`` reads through the loader criterion, so a deleted row is unseen."""
    from lemely.db.models.attempts import Upload

    api, student_id, upload_repo = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    owned = upload_repo.get_owned_upload(user_id=student_id, upload_id=up.json()["paperId"])
    assert owned is not None

    def status() -> UploadStatus:
        with pg_sessionmaker() as session:
            return session.scalars(
                select(Upload.status)
                .where(Upload.id == owned.id)
                .execution_options(**{INCLUDE_DELETED: True})
            ).one()

    # Presence before absence: a live upload takes the write.
    upload_repo.set_status(owned.id, UploadStatus.processing)
    assert status() is UploadStatus.processing

    with pg_sessionmaker.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == owned.id).values(deleted_at=datetime.now(UTC))
        )
    upload_repo.set_status(owned.id, UploadStatus.failed)
    assert status() is UploadStatus.processing


# ---------------------------------------------------------------------------
# Fail closed: a paper the binding gate rejected is never published.
# ---------------------------------------------------------------------------

_HELD_SENTENCE = (
    "We could not match some answers to their questions, so this paper has not been marked. "
    "Please check every page is included and in order, then upload it again."
)


def _binding(verdict: str, *, paper_check_failed: bool = True) -> BindingReport:
    return BindingReport(
        binder="label",
        verdict=verdict,  # type: ignore[arg-type]
        checks=[
            BindingCheck(
                id="G1",
                passed=not paper_check_failed,
                scope="paper",
                detail="DISTINCTIVE reason naming question 2.",
            ),
            BindingCheck(
                id="G5",
                passed=False,
                scope="question",
                question_ids=["2"],
                detail="Question 2 has no label.",
            ),
        ],
    )


class _Published:
    """Spies on everything a successful correction would publish, store or announce."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[str] = []
        for name in ("award_xp_safely", "notify_safely", "_alert_teachers_and_parents"):
            monkeypatch.setattr(student, name, lambda *_a, _n=name, **_k: self.calls.append(_n))


def _correct(
    client: tuple[TestClient, str, StudentUploadRepository],
) -> tuple[list[dict[str, object]], UploadStatus, str]:
    """Upload, run /correct, and return its frames, the upload's final status, and its id."""
    api, student_id, upload_repo = client
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    paper_id = up.json()["paperId"]
    resp = api.post("/api/student/correct", json={"paperId": paper_id})
    assert resp.status_code == 200
    frames = [
        json.loads(frame.removeprefix("data: "))
        for frame in resp.text.split("\n\n")
        if frame.startswith("data: {")
    ]
    owned = upload_repo.get_owned_upload(user_id=student_id, upload_id=paper_id)
    assert owned is not None
    with upload_repo._sm() as session:
        from lemely.db.models.attempts import Upload

        row = session.get(Upload, owned.id)
        assert row is not None
        return frames, row.status, str(owned.id)


def _attempt_count(pg_sessionmaker: sessionmaker[Session]) -> int:
    with pg_sessionmaker() as session:
        return len(session.scalars(select(Attempt)).all())


def _extracted_with(binding: BindingReport | None) -> ExtractedAnswers:
    return _extracted().model_copy(update={"binding": binding})


def _hold_after_marking(monkeypatch: pytest.MonkeyPatch, binding: BindingReport) -> None:
    """Real marking, with the correction coming back carrying ``binding``."""
    from lemely.io.correction_ai import correct_paper as real_correct_paper
    from lemely.web.services import grading as grading_service

    def _correct_with_report(**kwargs: object) -> CorrectionResult:
        return real_correct_paper(**kwargs).model_copy(update={"binding": binding})  # type: ignore[arg-type]

    monkeypatch.setattr(grading_service, "correct_paper", _correct_with_report)


def test_student_upload_held_before_marking_makes_no_marking_call(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marked: list[object] = []
    monkeypatch.setattr(
        student, "extract_answers", lambda *a, **k: _extracted_with(_binding("hold"))
    )
    monkeypatch.setattr(student, "grade_paper", lambda *a, **k: marked.append(a))

    with structlog.testing.capture_logs() as logs:
        frames, status, upload_id = _correct(client)

    assert marked == []
    assert status == UploadStatus.failed
    assert [f["message"] for f in frames if f["type"] == "error"] == [_HELD_SENTENCE]
    (held,) = [e for e in logs if e["event"] == "binding_held"]
    assert held["upload_id"] == upload_id
    assert held["verdict"] == "hold"
    assert held["stage"] == "before_marking"
    assert held["failed_checks"] == ["G1", "G5"]


def test_student_upload_held_after_marking_persists_nothing(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``retry`` after marking is blocked exactly like ``hold``: there is no retry left."""
    _hold_after_marking(monkeypatch, _binding("retry"))

    with structlog.testing.capture_logs() as logs:
        frames, status, _ = _correct(client)

    assert _attempt_count(pg_sessionmaker) == 0
    assert status == UploadStatus.failed
    assert not any(f.get("phase") == "complete" for f in frames)
    (held,) = [e for e in logs if e["event"] == "binding_held"]
    assert held["verdict"] == "retry"
    assert held["stage"] == "after_marking"


def test_student_upload_held_sets_failed_and_sends_the_binding_message(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _hold_after_marking(monkeypatch, _binding("hold"))

    frames, status, _ = _correct(client)

    assert status == UploadStatus.failed
    assert [f["message"] for f in frames if f["type"] == "error"] == [_HELD_SENTENCE]
    # The gate's reasons can quote question ids; they never reach the student.
    assert "DISTINCTIVE" not in json.dumps(frames)


@pytest.mark.parametrize("stage", ["before_marking", "after_marking"])
def test_held_paper_awards_no_xp_and_sends_no_grade_ready(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    published = _Published(monkeypatch)
    if stage == "before_marking":
        monkeypatch.setattr(
            student, "extract_answers", lambda *a, **k: _extracted_with(_binding("hold"))
        )
    else:
        _hold_after_marking(monkeypatch, _binding("hold"))

    _correct(client)

    # No XP, no "your paper is marked" notification, no at-risk alert.
    assert published.calls == []


def test_paper_with_no_report_is_published_as_before(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published = _Published(monkeypatch)
    monkeypatch.setattr(student, "extract_answers", lambda *a, **k: _extracted_with(None))

    frames, status, _ = _correct(client)

    assert status == UploadStatus.complete
    assert _attempt_count(pg_sessionmaker) == 1
    assert any(f.get("phase") == "complete" for f in frames)
    assert published.calls == ["award_xp_safely", "notify_safely", "_alert_teachers_and_parents"]


def test_paper_with_pass_verdict_and_question_scope_failures_is_published(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``pass`` verdict publishes even when single questions failed their checks."""
    published = _Published(monkeypatch)
    passing = _binding("pass", paper_check_failed=False)
    monkeypatch.setattr(student, "extract_answers", lambda *a, **k: _extracted_with(passing))
    _hold_after_marking(monkeypatch, passing)

    frames, status, _ = _correct(client)

    assert status == UploadStatus.complete
    assert _attempt_count(pg_sessionmaker) == 1
    assert any(f.get("phase") == "complete" for f in frames)
    assert published.calls == ["award_xp_safely", "notify_safely", "_alert_teachers_and_parents"]


# ---------------------------------------------------------------------------
# The upload job with a real extraction: label streams in, rows and frames out.
#
# The model is a fake that returns recorded label streams
# (tests/fixtures/binding/0625_w24_41/streams/); the extractor, the binder, the
# gate, `correct_paper` (marker stubbed), `grade_paper` and `persist_correction`
# are all real.
# ---------------------------------------------------------------------------


@pytest.fixture
def label_client(
    settings: Settings,
    pg_sessionmaker: sessionmaker[Session],
    corpus_repo: SchemeCorpusRepository,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Iterator[tuple[TestClient, str, StudentUploadRepository]]:
    import json as _json

    from lemely.io import correction_ai
    from tests.test_extraction_binding import _client, _Marker, _Model

    scheme = MarkScheme.model_validate(
        _json.loads(Path("corpus/mark-schemes/0625_w24_ms_41.json").read_text(encoding="utf-8"))
    )
    student_id = _seed_user(pg_sessionmaker, Role.student)
    upload_repo = StudentUploadRepository(pg_sessionmaker)
    attempt_repo = AttemptRepository(pg_sessionmaker)
    gemini, _genai = _client(tmp_path)
    holder = _Model()
    monkeypatch.setattr(gemini, "generate_structured", holder)
    marker = _Marker()
    monkeypatch.setattr(
        correction_ai.AICorrector,
        "mark_question",
        lambda self, question, *a, **k: marker(self, question, *a, **k),
    )
    monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: scheme)

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_gemini_client] = lambda: gemini
    app.dependency_overrides[get_attempt_repo] = lambda: attempt_repo
    app.dependency_overrides[get_student_upload_repo] = lambda: upload_repo
    storage_backend = FakeStorageBackend()  # one instance: upload and correct must share it
    app.dependency_overrides[get_storage_backend] = lambda: storage_backend
    app.dependency_overrides[get_scheme_corpus_repo] = lambda: corpus_repo
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=student_id, role="student"
    )
    app.dependency_overrides[get_user_mirror] = lambda: _PgUserMirror(pg_sessionmaker)
    app.dependency_overrides[get_notification_service] = lambda: NotificationService(
        pg_sessionmaker, NotificationPreferencesService(pg_sessionmaker)
    )
    app.dependency_overrides[get_push_transport] = RecordingPushTransport
    app.dependency_overrides[get_marking_progress_repo] = lambda: MarkingProgressRepository(
        pg_sessionmaker
    )
    api = TestClient(app)
    api.model = holder  # type: ignore[attr-defined]
    api.marker = marker  # type: ignore[attr-defined]
    yield api, student_id, upload_repo
    app.dependency_overrides.clear()


def _scan_19_pages(tmp_path: Path) -> bytes:
    from PIL import Image

    path = tmp_path / "scan19.pdf"
    images = [Image.new("RGB", (100, 140), color="white") for _ in range(19)]
    images[0].save(path, "PDF", save_all=True, append_images=images[1:])
    return path.read_bytes()


def _frames(text: str) -> list[dict[str, object]]:
    return [
        json.loads(frame.removeprefix("data: "))
        for frame in text.split("\n\n")
        if frame.startswith("data: {")
    ]


@pytest.mark.parametrize("has_teacher", [True, False])
def test_an_unaligned_leaf_is_persisted_dropped_flagged_queued_and_has_no_panel(
    label_client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    tmp_path: Path,
    has_teacher: bool,
) -> None:
    """The panel is withheld while a teacher can see the row; a student in no class keeps it."""
    from lemely.db.class_repo import ClassService
    from tests.test_extraction_binding import _items, _run, _without_label

    api, student_id, upload_repo = label_client
    if has_teacher:
        teacher = _seed_user(pg_sessionmaker, Role.teacher)
        classes = ClassService(pg_sessionmaker)
        cls = classes.create_class(teacher, "Physics 10A")
        assert cls.join_code is not None
        classes.join_by_code(student_id, cls.join_code)
    # The reader missed the label (i) of 4(b), in both reads: leaf 4b_i has no label to
    # bind to and no read holds an answer for it.
    api.model.replies = {  # type: ignore[attr-defined]
        "first": _items(_without_label(_run(4), "(i)", 9)),
        "second": _items(_without_label(_run(4), "(i)", 9)),
    }
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", _scan_19_pages(tmp_path), "application/pdf")},
    )
    assert up.status_code == 200, up.text

    resp = api.post("/api/student/correct", json={"paperId": up.json()["paperId"]})

    assert resp.status_code == 200
    frames = _frames(resp.text)
    assert not [f for f in frames if f["type"] == "error"], resp.text
    (complete,) = [f for f in frames if f.get("phase") == "complete"]
    by_id = {q["questionId"]: q for q in complete["questions"]}  # type: ignore[index, union-attr]
    # A question that was never read is never offered, whoever can see the row.
    assert by_id["4b_i"]["questionResultId"] is None
    assert "4b_i" not in api.marker.asked  # type: ignore[attr-defined]  # no marking call
    assert by_id["1a_i"]["questionResultId"] is not None
    with pg_sessionmaker() as session:
        row = session.scalars(
            select(QuestionResult).where(QuestionResult.question_id == "4b_i")
        ).one()
        assert row.marker_source.value == "dropped"
        assert row.needs_teacher_review is True
        assert (row.review_reason or "").startswith("binding unverified:")
        assert row.awarded_marks == 0
        queue = session.scalars(
            select(ReviewQueueItem).where(ReviewQueueItem.question_result_id == row.id)
        ).all()
        assert [(r.reason.value, r.status.value) for r in queue] == [("low_confidence", "open")]


def test_a_leaf_read_in_one_of_two_reads_is_marked_flagged_and_queued(
    label_client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    """One read missed the label, the other bound the answer: marked from it, and in review."""
    from tests.test_extraction_binding import _items, _run, _without_label

    api, _student_id, _upload_repo = label_client
    # The first read missed the label (i) of 4(b); the second read has it and binds the
    # answer with no doubt. The leaf is not a zero waiting for a teacher: the answer one
    # read bound is marked, and the row says where it came from.
    api.model.replies = {  # type: ignore[attr-defined]
        "first": _items(_without_label(_run(4), "(i)", 9)),
        "second": _items(_run(1)),
    }
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", _scan_19_pages(tmp_path), "application/pdf")},
    )
    assert up.status_code == 200, up.text

    resp = api.post("/api/student/correct", json={"paperId": up.json()["paperId"]})

    assert resp.status_code == 200
    frames = _frames(resp.text)
    assert not [f for f in frames if f["type"] == "error"], resp.text
    (complete,) = [f for f in frames if f.get("phase") == "complete"]
    by_id = {q["questionId"]: q for q in complete["questions"]}  # type: ignore[index, union-attr]
    assert "4b_i" in api.marker.asked  # type: ignore[attr-defined]  # a marking call was made
    assert by_id["4b_i"]["questionResultId"] is not None
    with pg_sessionmaker() as session:
        row = session.scalars(
            select(QuestionResult).where(QuestionResult.question_id == "4b_i")
        ).one()
        assert row.marker_source.value == "ai"
        assert row.awarded_marks == row.maximum_marks > 0  # the stand-in marker gives full marks
        assert row.needs_teacher_review is True
        reasons = (row.review_reason or "").split(" | ")
        assert (
            "binding unverified: this answer was found in only one of two readings of the "
            "scan and is marked from that reading"
        ) in reasons
        queue = session.scalars(
            select(ReviewQueueItem).where(ReviewQueueItem.question_result_id == row.id)
        ).all()
        assert [(r.reason.value, r.status.value) for r in queue] == [("low_confidence", "open")]


def test_a_bare_string_item_in_both_reads_holds_the_paper_and_persists_nothing(
    label_client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    tmp_path: Path,
) -> None:
    import copy

    from tests.test_extraction_binding import _items, _run

    api, student_id, upload_repo = label_client
    spoiled = copy.deepcopy(_run(1))
    spoiled[53] = "a bare string where an item should be"
    api.model.replies = {  # type: ignore[attr-defined]
        "first": _items(spoiled),
        "second": _items(copy.deepcopy(spoiled)),
    }
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", _scan_19_pages(tmp_path), "application/pdf")},
    )
    paper_id = up.json()["paperId"]

    resp = api.post("/api/student/correct", json={"paperId": paper_id})

    frames = _frames(resp.text)
    assert [f["message"] for f in frames if f["type"] == "error"] == [_HELD_SENTENCE]
    assert not any(f.get("phase") == "complete" for f in frames)
    with pg_sessionmaker() as session:
        assert session.scalars(select(Attempt)).all() == []
        assert session.scalars(select(QuestionResult)).all() == []
    owned = upload_repo.get_owned_upload(user_id=student_id, upload_id=paper_id)
    assert owned is not None
    with upload_repo._sm() as session:
        from lemely.db.models.attempts import Upload

        row = session.get(Upload, owned.id)
        assert row is not None and row.status == UploadStatus.failed


# ---------------------------------------------------------------------------
# Live marking progress (redesign L6, Task 3).
# ---------------------------------------------------------------------------


def _upload_scan(api: TestClient) -> str:
    up = api.post(
        "/api/student/uploads",
        files={"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert up.status_code == 200, up.text
    return str(up.json()["paperId"])


def _lose_the_run(sm: sessionmaker[Session], paper_id: str) -> None:
    """Age the live run's clock past the stale window, the one way a second run gets in.

    A paper has one live run. Two runs overlap only when the first is judged lost (no
    word from it for :data:`student.MARKING_RUN_STALE_AFTER`) while its worker is in
    fact still marking, and a retry takes over.
    """
    from lemely.db.models.attempts import Upload

    lost_at = datetime.now(UTC) - student.MARKING_RUN_STALE_AFTER - timedelta(minutes=1)
    with sm.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == uuid.UUID(paper_id)).values(updated_at=lost_at)
        )


def test_correct_records_progress_and_reuses_stored_metadata(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    api, _, upload_repo = client
    paper_id = _upload_scan(api)
    stored = ExamMetadata(
        subject_code="0625",
        paper_number=1,
        paper_variant=2,
        session_month="May/June",
        session_year=2020,
    )
    upload_repo.set_metadata(uuid.UUID(paper_id), stored)
    resp = api.post("/api/student/correct", json={"paperId": paper_id})
    assert resp.headers["x-accel-buffering"] == "no"
    snap = MarkingProgressRepository(pg_sessionmaker).get(uuid.UUID(paper_id))
    assert snap is not None
    assert snap.stage == "done"
    assert [q.id for q in snap.questions] == ["1", "2"]
    assert snap.done == 2
    assert upload_repo.get_metadata(uuid.UUID(paper_id)) == stored


def test_progress_is_seeded_with_the_leaf_ids_the_marker_emits(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A parent question is not marked; its parts are, so the board waits for the parts.

    Seeded with the parent ``1``, both parts would be appended beside it and ``1`` would wait
    forever, so the board read two of three after every question had finished.
    """
    nested = MarkScheme.model_validate(
        {
            "metadata": _mcq_scheme().metadata.model_dump(mode="json") | {"maximum_mark": 3},
            "questions": [
                {
                    "id": "1",
                    "marks": 2,
                    "type": "recall",
                    "parts": [
                        {"id": "1(a)", "marks": 1, "type": "mcq", "mcq_answer": "A"},
                        {"id": "1(b)", "marks": 1, "type": "mcq", "mcq_answer": "B"},
                    ],
                },
                {"id": "2", "marks": 1, "type": "mcq", "mcq_answer": "C"},
            ],
        }
    )
    monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: nested)

    def _stop(*_a: object, **_k: object) -> None:
        raise RuntimeError("stop once the board is seeded")

    monkeypatch.setattr(student, "grade_paper", _stop)
    api, _, _ = client
    paper_id = _upload_scan(api)
    api.post("/api/student/correct", json={"paperId": paper_id})

    snap = MarkingProgressRepository(pg_sessionmaker).get(uuid.UUID(paper_id))
    assert snap is not None
    assert [q.id for q in snap.questions] == ["1(a)", "1(b)", "2"]


def test_an_older_run_cannot_write_progress_into_a_newer_one(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every progress write carries the run's attempt, so a run reset off the board is fenced out.

    The progress board has its own fence, apart from the claim: a run whose attempt was
    raised by a newer ``reset`` can no longer move the board, but it still owns the paper
    (its claim token is untouched), so it marks and stores its result as usual.
    """
    api, _, _ = client
    paper_id = _upload_scan(api)
    repo = MarkingProgressRepository(pg_sessionmaker)
    real_extract = student.extract_answers

    def superseded_mid_run(*args: object, **kwargs: object) -> ExtractedAnswers:
        repo.reset(uuid.UUID(paper_id), owner_kind="student")
        return cast("ExtractedAnswers", real_extract(*args, **kwargs))

    monkeypatch.setattr(student, "extract_answers", superseded_mid_run)

    resp = api.post("/api/student/correct", json={"paperId": paper_id})

    # The run still owns the paper, so it completes; the board belongs to the newer attempt.
    assert len(_complete_frames(resp.text)) == 1
    assert _error_messages(resp.text) == []
    snap = repo.get(uuid.UUID(paper_id))
    assert snap is not None
    assert snap.attempt == 2
    assert snap.stage is None
    assert snap.questions == ()
    assert snap.error is None


@pytest.mark.parametrize("stale_outcome", ["completes", "fails"])
def test_a_superseded_run_cannot_overwrite_the_current_runs_result(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    stale_outcome: str,
) -> None:
    """Run A is dropped by its browser and keeps marking; run B starts and finishes first.

    When A then ends, whichever way, B's result stays the paper's result: no second
    attempt is saved and the upload does not flip to ``failed``.
    """
    import threading

    from lemely.db.models.attempts import Upload

    api, _, _ = client
    paper_id = _upload_scan(api)
    repo = MarkingProgressRepository(pg_sessionmaker)
    real_grade = student.grade_paper
    lock = threading.Lock()
    started: list[str] = []
    a_in_grade, release_a = threading.Event(), threading.Event()

    def gated_grade(*args: object, **kwargs: object) -> object:
        with lock:
            name = "a" if not started else "b"
            started.append(name)
        if name == "a":
            a_in_grade.set()
            assert release_a.wait(15), "run A was never released"
            if stale_outcome == "fails":
                raise RuntimeError("the stale run blew up")
        return real_grade(*args, **kwargs)

    monkeypatch.setattr(student, "grade_paper", gated_grade)
    texts: dict[str, str] = {}

    def post_a() -> None:
        resp = TestClient(api.app).post("/api/student/correct", json={"paperId": paper_id})
        texts["a"] = resp.text

    run_a = threading.Thread(target=post_a, daemon=True)
    try:
        run_a.start()
        assert a_in_grade.wait(15), "run A never reached grading"
        _lose_the_run(pg_sessionmaker, paper_id)
        texts["b"] = api.post("/api/student/correct", json={"paperId": paper_id}).text
    finally:
        release_a.set()
        run_a.join(15)
    assert not run_a.is_alive()

    assert len(_complete_frames(texts["b"])) == 1
    assert _complete_frames(texts["a"]) == []
    with pg_sessionmaker() as session:
        assert len(session.scalars(select(Attempt)).all()) == 1
        row = session.get(Upload, uuid.UUID(paper_id))
        assert row is not None
        assert row.status == UploadStatus.complete
    snap = repo.get(uuid.UUID(paper_id))
    assert snap is not None
    assert (snap.attempt, snap.stage, snap.error) == (2, "done", None)


def test_a_stuck_first_progress_write_cannot_advance_a_failed_run(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A recorder that outlives its ``stop`` timeout must not move a failed run to ``mark``.

    The first question's write is gated inside the recorder thread, so ``stop`` times out
    and the run finishes failing (error stored, upload ``failed``, stream ended). Only then
    is the write released: it lands on the run's own attempt but finds the failure.
    """
    import functools
    import threading

    from lemely.db.models.attempts import Upload
    from lemely.runtime.events import EventType, bus
    from lemely.web.services.marking_progress import ProgressRecorder

    api, _, _ = client
    paper_id = _upload_scan(api)
    repo = MarkingProgressRepository(pg_sessionmaker)
    entered, release = threading.Event(), threading.Event()
    real_mark_question = MarkingProgressRepository.mark_question

    def gated_mark_question(
        self: MarkingProgressRepository, pid: uuid.UUID, question_id: str, **kwargs: object
    ) -> None:
        entered.set()
        assert release.wait(15), "the first write was never released"
        real_mark_question(self, pid, question_id, **kwargs)  # type: ignore[arg-type]

    def fail_once_the_first_write_is_in_flight(*_a: object, **_k: object) -> None:
        bus.publish(EventType.MARKING_PROGRESS, question_id="1", index=0, total=2)
        assert entered.wait(15), "the recorder never started the first write"
        raise RuntimeError("marking blew up")

    monkeypatch.setattr(student, "grade_paper", fail_once_the_first_write_is_in_flight)
    monkeypatch.setattr(MarkingProgressRepository, "mark_question", gated_mark_question)
    monkeypatch.setattr(
        student, "ProgressRecorder", functools.partial(ProgressRecorder, stop_timeout_seconds=0.2)
    )

    try:
        resp = api.post("/api/student/correct", json={"paperId": paper_id})
    finally:
        release.set()
    assert _error_messages(resp.text) == [student.MARKING_FAILED_MESSAGE]

    recorder_name = f"lemely-progress-{paper_id}"
    deadline = time.monotonic() + 10
    while any(t.name == recorder_name for t in threading.enumerate()):
        assert time.monotonic() < deadline, "the stuck recorder write never finished"
        time.sleep(0.01)

    snap = repo.get(uuid.UUID(paper_id))
    assert snap is not None
    assert snap.stage == "extract"
    assert [(q.id, q.state) for q in snap.questions] == [("1", "waiting"), ("2", "waiting")]
    assert snap.error == student.MARKING_FAILED_MESSAGE
    with pg_sessionmaker() as session:
        row = session.get(Upload, uuid.UUID(paper_id))
        assert row is not None
        assert row.status == UploadStatus.failed


def test_a_failed_run_stops_a_tile_only_after_the_recorder_has_drained(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A queued MARKING_PROGRESS must land before ``stop_current``, never after it.

    Question 2's write is slow, so it is still in flight when marking raises. If the run
    stopped the tile first, the late write would flip the stopped tile back to done and
    the tile that was really being marked (question 3) would stay "waiting".
    """
    from lemely.runtime.events import EventType, bus

    api, _, _ = client
    three = MarkScheme.model_validate(
        {
            "metadata": {
                "subject": "Physics",
                "subject_code": "0625",
                "paper_number": 2,
                "paper_variant": 2,
                "session_month": "May/June",
                "session_year": 2020,
                "paper_type": "mcq",
                "maximum_mark": 3,
                "scheme_format": "mcq",
            },
            "questions": [
                {"id": str(n), "marks": 1, "type": "mcq", "mcq_answer": "A"} for n in (1, 2, 3)
            ],
        }
    )
    monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: three)
    paper_id = _upload_scan(api)
    repo = MarkingProgressRepository(pg_sessionmaker)

    def fail_mid_marking(*args: object, **kwargs: object) -> None:
        bus.publish(EventType.MARKING_PROGRESS, question_id="1", index=0, total=3)
        deadline = time.monotonic() + 5
        while (snap := repo.get(uuid.UUID(paper_id))) is None or snap.stage != "mark":
            if time.monotonic() > deadline:
                raise TimeoutError("question 1 was never recorded")
            time.sleep(0.01)
        bus.publish(EventType.MARKING_PROGRESS, question_id="2", index=1, total=3)
        raise RuntimeError("marking blew up")

    real_mark_question = MarkingProgressRepository.mark_question

    def slow_mark_question(
        self: MarkingProgressRepository, pid: uuid.UUID, question_id: str, **kwargs: object
    ) -> None:
        if question_id == "2":
            time.sleep(0.3)
        real_mark_question(self, pid, question_id, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(student, "grade_paper", fail_mid_marking)
    monkeypatch.setattr(MarkingProgressRepository, "mark_question", slow_mark_question)

    resp = api.post("/api/student/correct", json={"paperId": paper_id})

    # The exception's own text is for the log; the student gets the fixed sentence.
    assert _error_messages(resp.text) == [student.MARKING_FAILED_MESSAGE]
    assert "marking blew up" not in resp.text
    assert "[DONE]" in resp.text
    snap = repo.get(uuid.UUID(paper_id))
    assert snap is not None
    assert [(q.id, q.state) for q in snap.questions] == [
        ("1", "done"),
        ("2", "done"),
        ("3", "stopped"),
    ]


def _complete_frames(text: str) -> list[dict[str, object]]:
    return [
        f for f in _frames(text) if f["type"] == "marking_progress" and f.get("phase") == "complete"
    ]


def _error_messages(text: str) -> list[object]:
    return [f["message"] for f in _frames(text) if f["type"] == "error"]


def test_overlapping_runs_on_one_paper_never_hear_each_others_events(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run the browser dropped keeps marking; a second run on the same paper must not hear it.

    Both runs hold at ``grade_paper``. Run A is then released and publishes an event of
    its own and its ``complete`` frame while run B is still waiting: none of that may
    reach B's progress row or B's stream.
    """
    import threading

    from lemely.runtime.events import EventType, bus

    api, _, _ = client
    paper_id = _upload_scan(api)
    repo = MarkingProgressRepository(pg_sessionmaker)
    real_grade = student.grade_paper
    lock = threading.Lock()
    started: list[str] = []
    in_grade = {"a": threading.Event(), "b": threading.Event()}
    release = {"a": threading.Event(), "b": threading.Event()}

    def gated_grade(*args: object, **kwargs: object) -> object:
        with lock:
            name = "a" if not started else "b"
            started.append(name)
        in_grade[name].set()
        assert release[name].wait(15), f"run {name} was never released"
        if name == "a":
            bus.publish(EventType.MARKING_PROGRESS, question_id="A-ONLY", index=0, total=1)
        return real_grade(*args, **kwargs)

    monkeypatch.setattr(student, "grade_paper", gated_grade)

    texts: dict[str, str] = {}

    def post(name: str) -> None:
        texts[name] = (
            TestClient(api.app).post("/api/student/correct", json={"paperId": paper_id}).text
        )

    runs = {n: threading.Thread(target=post, args=(n,), daemon=True) for n in ("a", "b")}
    try:
        runs["a"].start()
        assert in_grade["a"].wait(15), "run A never reached grading"
        _lose_the_run(pg_sessionmaker, paper_id)
        runs["b"].start()
        assert in_grade["b"].wait(15), "run B never reached grading"

        release["a"].set()
        runs["a"].join(15)
        assert not runs["a"].is_alive()
        # Give B's recorder (it polls every 0.2 s) time to apply anything it was wrongly sent.
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            snap = repo.get(uuid.UUID(paper_id))
            if snap is not None and snap.stage in ("mark", "done"):
                break
            time.sleep(0.02)
        mid = repo.get(uuid.UUID(paper_id))
    finally:
        release["a"].set()
        release["b"].set()
        runs["b"].join(15)

    assert mid is not None
    assert mid.attempt == 2
    assert mid.stage == "extract"
    assert [(q.id, q.state) for q in mid.questions] == [("1", "waiting"), ("2", "waiting")]

    # B claimed the paper second, so B owns it: A's claim was taken over and it saves nothing,
    # while B completes (the result and status of the run claimed over are covered separately
    # by ``test_a_superseded_run_cannot_overwrite_the_current_runs_result``).
    assert _complete_frames(texts["a"]) == []
    assert _error_messages(texts["a"]) == [student._ALREADY_MARKING_DETAIL]
    assert len(_complete_frames(texts["b"])) == 1
    assert "A-ONLY" in texts["a"]
    assert "A-ONLY" not in texts["b"]
    final = repo.get(uuid.UUID(paper_id))
    assert final is not None
    assert [q.id for q in final.questions] == ["1", "2"]


def test_failing_progress_writes_never_fail_a_paid_run(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api, _, _ = client
    paper_id = _upload_scan(api)

    def lock_timeout(*_a: object, **_k: object) -> None:
        raise OperationalError("UPDATE marking_progress", {}, Exception("lock timeout"))

    monkeypatch.setattr(MarkingProgressRepository, "set_stage", lock_timeout)
    monkeypatch.setattr(MarkingProgressRepository, "seed_questions", lock_timeout)

    resp = api.post("/api/student/correct", json={"paperId": paper_id})

    assert _error_messages(resp.text) == []
    assert len(_complete_frames(resp.text)) == 1
    assert "[DONE]" in resp.text
    with pg_sessionmaker() as session:
        from lemely.db.models.attempts import Upload

        assert len(session.scalars(select(Attempt)).all()) == 1
        row = session.get(Upload, uuid.UUID(paper_id))
        assert row is not None
        assert row.status == UploadStatus.complete


def test_a_failing_stage_write_still_reports_a_missing_mark_scheme(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api, _, _ = client
    paper_id = _upload_scan(api)
    monkeypatch.setattr(student, "resolve_mark_scheme", lambda *a, **k: None)

    def lock_timeout(*_a: object, **_k: object) -> None:
        raise OperationalError("UPDATE marking_progress", {}, Exception("lock timeout"))

    monkeypatch.setattr(MarkingProgressRepository, "set_stage", lock_timeout)

    resp = api.post("/api/student/correct", json={"paperId": paper_id})

    assert _error_messages(resp.text) == []
    assert "No mark scheme available for this paper" in resp.text
    assert "[DONE]" in resp.text
    with pg_sessionmaker() as session:
        from lemely.db.models.attempts import Upload

        row = session.get(Upload, uuid.UUID(paper_id))
        assert row is not None
        assert row.status == UploadStatus.failed


def test_a_database_error_never_reaches_the_students_error_frame(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    api, _, _ = client

    def db_down(*_a: object, **_k: object) -> None:
        raise OperationalError(
            "SELECT secret_column FROM payments WHERE card = :card",
            {"card": "4242-DISTINCTIVE"},
            Exception("connection refused"),
        )

    monkeypatch.setattr(student, "grade_paper", db_down)
    paper_id = _upload_scan(api)

    with structlog.testing.capture_logs() as logs:
        resp = api.post("/api/student/correct", json={"paperId": paper_id})

    assert _error_messages(resp.text) == [student.MARKING_FAILED_MESSAGE]
    assert "secret_column" not in resp.text
    assert "DISTINCTIVE" not in resp.text
    assert "connection refused" not in resp.text
    assert [e["upload_id"] for e in logs if e["event"] == "marking_run_failed"] == [paper_id]
    with pg_sessionmaker() as session:
        from lemely.db.models.attempts import Upload

        row = session.get(Upload, uuid.UUID(paper_id))
        assert row is not None
        assert row.status == UploadStatus.failed


def test_a_scan_metadata_failure_warning_never_carries_the_error_text(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydantic import SecretStr

    api, _, _ = client

    class _Detector:
        def __init__(self, _client: object) -> None: ...

        def __call__(self, _scan_path: object) -> None:
            raise OperationalError(
                "SELECT secret_column FROM scans WHERE id = :id",
                {"id": "DISTINCTIVE"},
                Exception("connection refused"),
            )

    monkeypatch.setattr(student, "ScanMetadataExtractor", _Detector)
    base = cast("FastAPI", api.app).dependency_overrides[get_settings]()
    keyed = base.model_copy(update={"anthropic_api_key": SecretStr("k")})
    cast("FastAPI", api.app).dependency_overrides[get_settings] = lambda: keyed
    paper_id = _upload_scan(api)

    resp = api.post("/api/student/correct", json={"paperId": paper_id})

    warnings = [f["message"] for f in _frames(resp.text) if f["type"] == "warning"]
    assert warnings == [student.METADATA_DETECTION_FAILED_MESSAGE]
    assert "secret_column" not in resp.text
    assert "DISTINCTIVE" not in resp.text
    assert len(_complete_frames(resp.text)) == 1


# ---------------------------------------------------------------------------
# One live run per upload (fix round 4)
# ---------------------------------------------------------------------------


def _count_paid_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record every call to the two paid marking steps; a run that marks makes one of each."""
    calls: list[str] = []
    real_extract, real_grade = student.extract_answers, student.grade_paper

    def counted_extract(*args: object, **kwargs: object) -> object:
        calls.append("extract")
        return real_extract(*args, **kwargs)  # type: ignore[arg-type]

    def counted_grade(*args: object, **kwargs: object) -> object:
        calls.append("grade")
        return real_grade(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(student, "extract_answers", counted_extract)
    monkeypatch.setattr(student, "grade_paper", counted_grade)
    return calls


def _upload_row(sm: sessionmaker[Session], paper_id: str) -> tuple[UploadStatus, int]:
    """The upload's status and how many results were saved for it."""
    from lemely.db.models.attempts import Upload

    with sm() as session:
        row = session.get(Upload, uuid.UUID(paper_id))
        assert row is not None
        return row.status, len(session.scalars(select(Attempt)).all())


def test_two_concurrent_runs_on_one_paper_mark_it_once(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two ``/correct`` requests race for one paper (a double tap, two tabs).

    Both are queued on the paper's row and let go together. Exactly one claims the run
    and marks; the other is refused with a 409 before any paid call and leaves the paper
    and its progress alone.
    """
    import threading

    from tests.marking_fixtures import holding_upload_row, wait_for_lock_waiters

    api, _, _ = client
    paper_id = _upload_scan(api)
    paid = _count_paid_calls(monkeypatch)
    answers: list[tuple[int, str]] = []

    def post() -> None:
        resp = TestClient(api.app).post("/api/student/correct", json={"paperId": paper_id})
        answers.append((resp.status_code, resp.text))

    runs = [threading.Thread(target=post, daemon=True) for _ in range(2)]
    with holding_upload_row(pg_sessionmaker, uuid.UUID(paper_id)):
        for run in runs:
            run.start()
        assert wait_for_lock_waiters(pg_sessionmaker, 2), "the two runs never queued on the paper"
    for run in runs:
        run.join(15)
    assert not any(run.is_alive() for run in runs)

    assert sorted(paid) == ["extract", "grade"]
    assert sorted(status for status, _text in answers) == [200, 409]
    (marked,) = [text for status, text in answers if status == 200]
    (refused,) = [text for status, text in answers if status == 409]
    assert len(_complete_frames(marked)) == 1
    assert student._ALREADY_MARKING_DETAIL in refused
    assert _upload_row(pg_sessionmaker, paper_id) == (UploadStatus.complete, 1)
    snap = MarkingProgressRepository(pg_sessionmaker).get(uuid.UUID(paper_id))
    assert snap is not None
    assert (snap.attempt, snap.stage) == (1, "done")


def test_a_retry_while_the_run_is_live_is_refused_before_any_paid_call(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run A is reading the answers when the student taps "Mark" again.

    The second request is refused at once with a 409; A keeps the paper, completes, and is
    the only run that paid for marking. The refused request never touches A's progress.
    """
    import threading

    api, _, _ = client
    paper_id = _upload_scan(api)
    real_extract = student.extract_answers
    calls: list[str] = []
    a_in_extract, release_a = threading.Event(), threading.Event()

    def gated_extract(*args: object, **kwargs: object) -> object:
        calls.append("extract")
        if len(calls) == 1:
            a_in_extract.set()
            assert release_a.wait(15), "run A was never released"
        return real_extract(*args, **kwargs)

    monkeypatch.setattr(student, "extract_answers", gated_extract)
    texts: dict[str, str] = {}
    refused: list[Any] = []

    def post_a() -> None:
        texts["a"] = (
            TestClient(api.app).post("/api/student/correct", json={"paperId": paper_id}).text
        )

    run_a = threading.Thread(target=post_a, daemon=True)
    try:
        run_a.start()
        assert a_in_extract.wait(15), "run A never reached extraction"
        refused.append(api.post("/api/student/correct", json={"paperId": paper_id}))
        assert calls == ["extract"]
    finally:
        release_a.set()
        run_a.join(15)
    assert not run_a.is_alive()

    assert refused[0].status_code == 409
    assert refused[0].json()["detail"] == student._ALREADY_MARKING_DETAIL
    assert len(_complete_frames(texts["a"])) == 1
    assert _upload_row(pg_sessionmaker, paper_id) == (UploadStatus.complete, 1)
    snap = MarkingProgressRepository(pg_sessionmaker).get(uuid.UUID(paper_id))
    assert snap is not None
    assert (snap.attempt, snap.stage) == (1, "done")


def test_a_run_whose_progress_cannot_be_started_still_marks_the_paper(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Progress is a display: when its first write fails the paid run goes on without it.

    The run owns the paper through its claim, so nothing is unfenced; it owns no progress
    attempt, so it writes no progress, and the student gets the marks, not a database error.
    """
    from tests.marking_fixtures import refuse_progress_writes

    api, _, _ = client
    paper_id = _upload_scan(api)
    refuse_progress_writes(pg_sessionmaker)

    with structlog.testing.capture_logs() as logs:
        resp = api.post("/api/student/correct", json={"paperId": paper_id})

    assert _error_messages(resp.text) == []
    assert len(_complete_frames(resp.text)) == 1
    assert "marking_progress is unavailable" not in resp.text
    assert "[DONE]" in resp.text
    assert _upload_row(pg_sessionmaker, paper_id) == (UploadStatus.complete, 1)
    assert MarkingProgressRepository(pg_sessionmaker).get(uuid.UUID(paper_id)) is None
    assert [e["upload_id"] for e in logs if e["event"] == "marking_progress_write_failed"] == [
        paper_id
    ]


def _keyed_for_detection(api: TestClient) -> None:
    """Give the app a scan-metadata key, so a run with no exam stored detects one."""
    from pydantic import SecretStr

    base = cast("FastAPI", api.app).dependency_overrides[get_settings]()
    keyed = base.model_copy(update={"anthropic_api_key": SecretStr("k")})
    cast("FastAPI", api.app).dependency_overrides[get_settings] = lambda: keyed


_CHOSEN = ExamMetadata(
    subject_code="0625",
    paper_number=2,
    paper_variant=2,
    session_month="May/June",
    session_year=2020,
)
_DETECTED = _CHOSEN.model_copy(update={"paper_variant": 1})


def test_a_runs_late_detection_never_overwrites_the_students_choice(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The student picks the exam while the run's detection is still reading the scan.

    The choice stays, and the run marks against it rather than its own late guess.
    """
    api, _, upload_repo = client
    _keyed_for_detection(api)
    paper_id = _upload_scan(api)

    class _Detector:
        def __init__(self, _client: object) -> None: ...

        def __call__(self, _scan_path: object) -> ExamMetadata:
            upload_repo.set_metadata(uuid.UUID(paper_id), _CHOSEN)
            return _DETECTED

    real_resolve = student.resolve_mark_scheme
    marked_against: list[object] = []

    def recording_resolve(*args: object, **kwargs: object) -> object:
        marked_against.append(kwargs.get("metadata"))
        return real_resolve(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(student, "ScanMetadataExtractor", _Detector)
    monkeypatch.setattr(student, "resolve_mark_scheme", recording_resolve)

    resp = api.post("/api/student/correct", json={"paperId": paper_id})

    assert upload_repo.get_metadata(uuid.UUID(paper_id)) == _CHOSEN
    assert marked_against == [_CHOSEN]
    assert len(_complete_frames(resp.text)) == 1


def test_a_run_claimed_over_drops_its_late_detection(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A newer run claims the paper while this run's detection is still reading.

    The older run's guess must not land on the newer run's paper: nothing is stored, and
    the older run ends with the claimed-over sentence and no result.
    """
    api, _, upload_repo = client
    _keyed_for_detection(api)
    paper_id = _upload_scan(api)

    class _Detector:
        def __init__(self, _client: object) -> None: ...

        def __call__(self, _scan_path: object) -> ExamMetadata:
            _lose_the_run(pg_sessionmaker, paper_id)
            claim = upload_repo.claim_run(
                uuid.UUID(paper_id), stale_after=student.MARKING_RUN_STALE_AFTER
            )
            assert claim is not None
            return _DETECTED

    monkeypatch.setattr(student, "ScanMetadataExtractor", _Detector)

    resp = api.post("/api/student/correct", json={"paperId": paper_id})

    assert upload_repo.get_metadata(uuid.UUID(paper_id)) is None
    assert _complete_frames(resp.text) == []
    assert _error_messages(resp.text) == [student._ALREADY_MARKING_DETAIL]
    assert _upload_row(pg_sessionmaker, paper_id) == (UploadStatus.processing, 0)


def test_a_recorder_that_fails_to_start_is_still_unsubscribed(
    client: tuple[TestClient, str, StudentUploadRepository],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lemely.runtime.events import bus

    api, _, _ = client
    paper_id = _upload_scan(api)
    subscribed: list[object] = []
    unsubscribed: list[object] = []
    real_subscribe, real_unsubscribe = bus.subscribe_queue, bus.unsubscribe_queue

    def spy_subscribe(*args: object, **kwargs: object) -> object:
        q = real_subscribe(*args, **kwargs)  # type: ignore[arg-type]
        subscribed.append(q)
        return q

    def spy_unsubscribe(q: object) -> None:
        unsubscribed.append(q)
        real_unsubscribe(q)  # type: ignore[arg-type]

    def cannot_start(_self: object) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(bus, "subscribe_queue", spy_subscribe)
    monkeypatch.setattr(bus, "unsubscribe_queue", spy_unsubscribe)
    monkeypatch.setattr(student.ProgressRecorder, "start", cannot_start)

    resp = api.post("/api/student/correct", json={"paperId": paper_id})

    # Progress is a display: the paid run goes on without a recorder.
    assert _error_messages(resp.text) == []
    assert len(_complete_frames(resp.text)) == 1
    assert len(subscribed) == 2  # the stream's own queue and the recorder's
    assert all(any(q is u for u in unsubscribed) for q in subscribed)


def test_a_malformed_stored_scan_metadata_row_does_not_fail_the_run(
    client: tuple[TestClient, str, StudentUploadRepository],
    pg_sessionmaker: sessionmaker[Session],
) -> None:
    from lemely.db.models.attempts import Upload

    api, _, _ = client
    paper_id = _upload_scan(api)
    with pg_sessionmaker.begin() as session:
        row = session.get(Upload, uuid.UUID(paper_id))
        assert row is not None
        row.metadata_json = {"subject_code": "not-a-code", "paper_number": 99}

    resp = api.post("/api/student/correct", json={"paperId": paper_id})

    assert _error_messages(resp.text) == []
    assert len(_complete_frames(resp.text)) == 1
    assert "validation error" not in resp.text.lower()
