"""Shared harness for the bulk-upload route and authz tests (cover-linking Task 7).

Real Postgres (the throwaway database of ``pg_sessionmaker``), the real repositories and routes.
Faked: object storage (``FakeStorageBackend``) and the marking run that an upload would start,
so a paper stays exactly as the test seeded it.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from lemely.core.cover_match import MatchOutcome
from lemely.core.schemas import ExamMetadata
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.orgs import ClassEnrollment, SchoolClass
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.models.users import User
from lemely.db.teacher_paper_repo import _stored_report
from lemely.db.upload_batch_repo import UploadBatchRepository
from lemely.io.scan_metadata import CoverRead
from lemely.runtime.config import Settings
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_gemini_client,
    get_history_store,
    get_scheme_corpus_repo,
    get_settings,
    get_storage_backend,
    get_teacher_paper_repo,
    get_upload_batch_repo,
)
from lemely.web.routers import teacher as teacher_router
from tests.cover_link_fixtures import World, repo_for, seed_world
from tests.marking_fixtures import (
    pg_sessionmaker,
    seed_teacher_paper,
    seed_user,
)
from tests.storage_fakes import FakeStorageBackend
from tests.test_attempt_repo import _report

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from fastapi.testclient import TestClient as Client
    from sqlalchemy.orm import Session, sessionmaker

PDF = b"%PDF-1.4 data"
RUN_STARTED = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
EXAM = ExamMetadata(
    subject_code="0625",
    paper_number=3,
    paper_variant=1,
    session_month="May/June",
    session_year=2020,
)


@dataclass
class Bulk:
    """The seeded world, the fake storage, and a client factory for any caller."""

    sm: sessionmaker[Session]
    w: World
    ahmed: uuid.UUID
    storage: FakeStorageBackend
    settings: Settings
    started: list[uuid.UUID] = field(default_factory=list)

    def client(self, user: uuid.UUID | None, role: Role = Role.teacher) -> Client:
        """A client acting as ``user`` (no auth at all when ``None``)."""
        app = create_app()
        sm = self.sm
        app.dependency_overrides[get_settings] = lambda: self.settings
        app.dependency_overrides[get_history_store] = lambda: MagicMock()
        app.dependency_overrides[get_gemini_client] = lambda: MagicMock()
        app.dependency_overrides[get_scheme_corpus_repo] = lambda: MagicMock()
        app.dependency_overrides[get_storage_backend] = lambda: self.storage
        app.dependency_overrides[get_teacher_paper_repo] = lambda: repo_for(sm)
        app.dependency_overrides[get_upload_batch_repo] = lambda: UploadBatchRepository(sm)
        if user is not None:
            app.dependency_overrides[get_auth_context] = lambda: AuthContext(
                user_id=str(user), role=role.value
            )
        return TestClient(app)

    def row(self, paper: uuid.UUID) -> TeacherPaper:
        with self.sm() as session:
            return session.scalars(sa.select(TeacherPaper).where(TeacherPaper.id == paper)).one()


@pytest.fixture
def bulk(
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> Bulk:
    sm = pg_sessionmaker
    w = seed_world(sm)
    # An extra "Ahmed" in T1's class C1: the plan's picker example wants one.
    ahmed = seed_user(sm, Role.student)
    with sm.begin() as session:
        user = session.get(User, ahmed)
        assert user is not None
        user.display_name = "Ahmed Said"
        c1 = session.scalars(
            sa.select(SchoolClass.id).where(
                SchoolClass.teacher_id == w.t1, SchoolClass.name == "C1"
            )
        ).one()
        session.add(ClassEnrollment(class_id=c1, student_id=ahmed))
    base = Settings()
    settings = base.model_copy(update={"gemini_api_key": None, "anthropic_api_key": None})
    state = Bulk(sm, w, ahmed, FakeStorageBackend(), settings)

    def start(paper_id: uuid.UUID, *_args: object, **_kwargs: object) -> bool:
        state.started.append(paper_id)
        return True

    monkeypatch.setattr(teacher_router, "_start_run_if_claimed", start)
    return state


# -- requests --------------------------------------------------------------------


def make_batch(client: Client, *, scheme: bool = False) -> str:
    files = {"mark_scheme": ("ms.pdf", PDF, "application/pdf")} if scheme else None
    resp = client.post("/api/papers/batches", files=files)
    assert resp.status_code == 201, resp.text
    return str(resp.json()["batchId"])


def upload(
    client: Client,
    batch_id: str | None = None,
    *,
    name: str = "scan.pdf",
    scheme: bool = False,
) -> Any:
    files: dict[str, tuple[str, bytes, str]] = {"scan": (name, PDF, "application/pdf")}
    if scheme:
        files["mark_scheme"] = ("own.pdf", PDF, "application/pdf")
    data = {"batch_id": batch_id} if batch_id is not None else None
    return client.post("/api/papers/upload", files=files, data=data)


def recent(client: Client, query: str = "") -> list[dict[str, Any]]:
    resp = client.get(f"/api/teacher/uploads/recent{query}")
    assert resp.status_code == 200, resp.text
    return list(resp.json()["uploads"])


# -- seeding -----------------------------------------------------------------------


def seed_batch(sm: sessionmaker[Session], owner: uuid.UUID, *, released: bool = False) -> uuid.UUID:
    from lemely.db.models.teacher_upload_batches import TeacherUploadBatch

    bid = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            TeacherUploadBatch(
                id=bid,
                uploaded_by=owner,
                released_at=datetime.now(UTC) if released else None,
                released_by=owner if released else None,
            )
        )
    return bid


def seed_marked(
    sm: sessionmaker[Session],
    owner: uuid.UUID,
    batch: uuid.UUID,
    *,
    link_state: str | None,
    student: uuid.UUID | None = None,
    **fields: Any,
) -> uuid.UUID:
    """A finished, marked paper in ``batch`` with the given stored link."""
    values: dict[str, Any] = {
        "batch_id": batch,
        "student_id": student,
        "link_state": link_state,
        "status": UploadStatus.complete,
        "report_json": _stored_report(_report()),
        "run_started_at": RUN_STARTED,
        "original_filename": "scan.pdf",
    }
    values.update(fields)
    return seed_teacher_paper(sm, owner, **values)


def seed_weak(
    bulk: Bulk, owner: uuid.UUID, batch: uuid.UUID, candidates: list[uuid.UUID] | None = None
) -> uuid.UUID:
    """A finished paper whose cover matched several students, none clearly: ``weak``."""
    paper = seed_marked(bulk.sm, owner, batch, link_state=None)
    scored = tuple((sid, 0.9 - 0.01 * i) for i, sid in enumerate(candidates or []))
    state = repo_for(bulk.sm).record_match(paper, MatchOutcome("weak", None, scored, 0.9, 0.0))
    assert state == "weak"
    return paper


def set_link_state(sm: sessionmaker[Session], paper: uuid.UUID, state: str) -> None:
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper).where(TeacherPaper.id == paper).values(link_state=state)
        )


# -- the cover reader and the grading pool -------------------------------------------


class FakeExtractor:
    """Stands in for ``ScanMetadataExtractor``; counts its cover reads."""

    def __init__(self, name: str | None = None, *, metadata: ExamMetadata | None = EXAM) -> None:
        self.name, self.metadata = name, metadata
        self.reads = 0

    def read_cover(self, _scan_path: Path, *, pages: int = 2) -> CoverRead:
        self.reads += 1
        return CoverRead(metadata=self.metadata, candidate_name=self.name)


class InlinePool:
    """A pool that runs the job on the caller's thread, so a test sees its outcome at once."""

    def submit(self, fn: Callable[..., object], *args: object) -> None:
        fn(*args)


def read_covers_with(monkeypatch: pytest.MonkeyPatch, extractor: FakeExtractor) -> None:
    """Make the cover retry run inline against ``extractor`` with detection configured."""
    monkeypatch.setattr(teacher_router, "_grading_pool", InlinePool())
    monkeypatch.setattr(teacher_router, "_detection_available", lambda _settings: True)
    monkeypatch.setattr(teacher_router, "ScanMetadataExtractor", lambda _client: extractor)


def fail_student_copies(monkeypatch: pytest.MonkeyPatch, *, times: int | None = None) -> list[int]:
    """Make the student's copy of a marking fail (``times`` times, or always); count the calls."""
    from lemely.db.attempt_repo import AttemptRepository

    calls: list[int] = []
    real = AttemptRepository._persist_in

    def flaky(self: AttemptRepository, *args: Any, **kwargs: Any) -> uuid.UUID:
        calls.append(1)
        if times is None or len(calls) <= times:
            raise RuntimeError("database fault")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(AttemptRepository, "_persist_in", flaky)
    return calls


__all__ = [
    "EXAM",
    "PDF",
    "Bulk",
    "FakeExtractor",
    "InlinePool",
    "bulk",
    "fail_student_copies",
    "make_batch",
    "pg_sessionmaker",
    "read_covers_with",
    "recent",
    "seed_batch",
    "seed_marked",
    "seed_weak",
    "set_link_state",
    "upload",
]
