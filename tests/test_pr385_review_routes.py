"""PR #385 review round: the paper check, the mark-scheme attach and the upload crops.

Real Postgres (the throwaway database of ``pg_sessionmaker``), the real repositories and
routes; object storage is the create-only fake.
"""

from __future__ import annotations

import asyncio
import json
import threading
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient

from lemely.db.models.attempts import Upload
from lemely.db.models.enums import UploadStatus
from lemely.db.upload_repo import StudentUploadRepository
from lemely.io.storage import StorageObjectNotFoundError
from lemely.web.deps import get_student_upload_repo
from lemely.web.routers.student import MARKING_RUN_STALE_AFTER
from lemely.web.services.marking_progress import scan_bytes_as_pdf
from tests.bulk_upload_fixtures import PDF, Bulk, bulk  # noqa: F401
from tests.marking_fixtures import pg_sessionmaker, seed_upload, seed_user  # noqa: F401
from tests.sandbox_fixtures import in_process_sandbox, sandboxed  # noqa: F401
from tests.storage_fakes import FakeStorageBackend
from tests.test_marking_detect import (
    CHOICE_BODY,
    CHOSEN,
    _client,
    _scheme_key,
    _scheme_put,
    _settings,
    _store_scan,
)
from tests.test_marking_pdf import _png

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session, sessionmaker

SCHEME_BYTES = b"%PDF-1.4 scheme"
CROPS = [
    {"page": 1, "corners": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]], "rotation": 0},
    {"page": 2, "corners": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]], "rotation": 90},
]


def _age(sm: sessionmaker[Session], pid: uuid.UUID, by: timedelta) -> None:
    """Move the run clock of ``pid`` back by ``by``."""
    with sm.begin() as session:
        session.execute(
            sa.update(Upload)
            .where(Upload.id == pid)
            .values(updated_at=datetime.now(UTC) - by, status=UploadStatus.processing)
        )


# -- the paper choice is serialised with the run claim (marking.py:445) ----------------------------


class _ClaimsAfterTheStatusCheck(StudentUploadRepository):
    """The run claims the paper right after the route read it as idle."""

    def __init__(self, sm: sessionmaker[Session], pid: uuid.UUID) -> None:
        super().__init__(sm)
        self._pid, self._claimed = pid, False

    def get_detail(self, **kwargs: Any) -> Any:
        detail = super().get_detail(**kwargs)
        if not self._claimed:
            self._claimed = True
            assert self.claim_run(self._pid, stale_after=MARKING_RUN_STALE_AFTER) is not None
        return detail


def test_a_paper_choice_loses_to_a_run_that_claimed_the_paper_after_the_status_check(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    api = _client(sm, student, settings, storage, found=False)
    cast("FastAPI", api.app).dependency_overrides[get_student_upload_repo] = lambda: (
        _ClaimsAfterTheStatusCheck(sm, pid)
    )

    resp = api.put(f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY)

    assert resp.status_code == 409
    assert (
        StudentUploadRepository(sm).get_metadata(pid) is None
    )  # the run reads no exam it was refused


def test_a_paper_choice_is_written_while_the_paper_is_idle_or_its_run_is_lost(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    repo = StudentUploadRepository(sm)
    student = seed_user(sm)
    idle = seed_upload(sm, student)
    failed = seed_upload(sm, student, status=UploadStatus.failed)
    lost = seed_upload(sm, student)
    _age(sm, lost, MARKING_RUN_STALE_AFTER + timedelta(minutes=1))

    for pid in (idle, failed, lost):
        assert repo.set_exam_choice(pid, CHOSEN, stale_after=MARKING_RUN_STALE_AFTER) is True
        assert repo.get_metadata(pid) == CHOSEN


def test_a_paper_choice_is_refused_for_a_live_run_a_marked_or_a_deleted_paper(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    repo = StudentUploadRepository(sm)
    student = seed_user(sm)
    live = seed_upload(sm, student)
    _age(sm, live, timedelta(minutes=1))
    marked = seed_upload(sm, student, status=UploadStatus.complete)
    gone = seed_upload(sm, student)
    with sm.begin() as session:
        session.execute(
            sa.update(Upload).where(Upload.id == gone).values(deleted_at=datetime.now(UTC))
        )

    for pid in (live, marked, gone):
        assert repo.set_exam_choice(pid, CHOSEN, stale_after=MARKING_RUN_STALE_AFTER) is False
    with sm() as session:
        stored = session.scalars(
            sa.select(Upload.metadata_json).where(Upload.id.in_([live, marked, gone])),
            execution_options={"include_deleted": True},
        ).all()
    assert stored == [None, None, None]


def test_a_paper_choice_keeps_the_run_clock_of_a_lost_run(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """A choice is not a run event: it must not make a dead run read as live again."""
    sm = pg_sessionmaker
    pid = seed_upload(sm, seed_user(sm))
    _age(sm, pid, MARKING_RUN_STALE_AFTER + timedelta(minutes=5))
    with sm() as session:
        before = session.get(Upload, pid).updated_at  # type: ignore[union-attr]

    assert StudentUploadRepository(sm).set_exam_choice(
        pid, CHOSEN, stale_after=MARKING_RUN_STALE_AFTER
    )

    with sm() as session:
        assert session.get(Upload, pid).updated_at == before  # type: ignore[union-attr]


# -- a scan never shares the mark scheme's key (marking.py:497) ------------------------------------


def _collide(sm: sessionmaker[Session], student: uuid.UUID) -> uuid.UUID:
    """An upload made before the guard: its scan sits at the scheme's own key."""
    return seed_upload(sm, student, filename="mark_scheme.pdf")


def test_a_scan_named_like_the_scheme_is_stored_under_its_own_key(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    api = _client(sm, student, settings, storage, found=False)

    resp = api.post(
        "/api/student/uploads",
        files={
            "scan": ("mark_scheme.pdf", b"%PDF-1.4 the scan", "application/pdf"),
            "mark_scheme": ("ms.pdf", SCHEME_BYTES, "application/pdf"),
        },
    )

    assert resp.status_code == 200, resp.text
    pid = uuid.UUID(resp.json()["paperId"])
    with sm() as session:
        path = session.get(Upload, pid).storage_path  # type: ignore[union-attr]
    assert path != _scheme_key(sm, pid)
    assert storage.download(settings.storage.bucket, path) == b"%PDF-1.4 the scan"
    assert storage.download(settings.storage.bucket, _scheme_key(sm, pid)) == SCHEME_BYTES


def test_a_scheme_is_not_attached_over_a_scan_that_holds_the_scheme_key(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = _collide(sm, student)
    _store_scan(sm, storage, settings, pid)
    api = _client(sm, student, settings, storage, found=False)

    resp = _scheme_put(api, pid, SCHEME_BYTES)

    assert resp.status_code == 409
    assert storage.download(settings.storage.bucket, _scheme_key(sm, pid)) == b"%PDF-1.4 fake"


def test_a_scan_at_the_scheme_key_is_not_reported_as_the_students_own_scheme(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = _collide(sm, student)
    _store_scan(sm, storage, settings, pid)
    api = _client(sm, student, settings, storage, found=False)

    resp = api.put(f"/api/student/uploads/{pid}/paper", json=CHOICE_BODY)

    assert resp.status_code == 200
    assert resp.json()["schemeSource"] == "none"


# -- a failed replacement keeps the previous scheme (marking.py:499) -------------------------------


class _FailsTheReplacement(FakeStorageBackend):
    """Fails the one upload that carries ``bad`` bytes; every other write succeeds."""

    def __init__(self, bad: bytes) -> None:
        super().__init__()
        self._bad = bad

    def upload(self, bucket: str, object_path: str, data: bytes, content_type: str | None) -> None:
        if data == self._bad:
            raise RuntimeError("storage unavailable")
        super().upload(bucket, object_path, data, content_type)


def test_a_failed_scheme_replacement_keeps_the_previous_scheme(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, settings = pg_sessionmaker, _settings(tmp_path, key=False)
    new = b"%PDF-1.4 the replacement"
    storage = _FailsTheReplacement(new)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    api = _client(sm, student, settings, storage, found=False)
    assert _scheme_put(api, pid, SCHEME_BYTES).status_code == 200

    failing = TestClient(api.app, raise_server_exceptions=False)
    resp = _scheme_put(failing, pid, new)

    assert resp.status_code == 500
    assert storage.download(settings.storage.bucket, _scheme_key(sm, pid)) == SCHEME_BYTES


def test_a_first_scheme_that_fails_to_store_leaves_nothing_behind(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, settings = pg_sessionmaker, _settings(tmp_path, key=False)
    storage = _FailsTheReplacement(SCHEME_BYTES)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    failing = TestClient(
        _client(sm, student, settings, storage, found=False).app, raise_server_exceptions=False
    )

    assert _scheme_put(failing, pid, SCHEME_BYTES).status_code == 500
    with pytest.raises(StorageObjectNotFoundError):
        storage.download(settings.storage.bucket, _scheme_key(sm, pid))


def test_a_replaced_scheme_is_the_new_one(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    api = _client(sm, student, settings, storage, found=False)
    newer = b"%PDF-1.4 newer"

    assert _scheme_put(api, pid, SCHEME_BYTES).status_code == 200
    assert _scheme_put(api, pid, newer).status_code == 200

    assert storage.download(settings.storage.bucket, _scheme_key(sm, pid)) == newer


# A scheme write and a run claim never interleave.


def test_a_scheme_is_not_stored_for_a_run_that_claimed_the_paper_after_the_status_check(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    """The run reads the scheme it would have read anyway, not bytes the student was refused."""
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    api = _client(sm, student, settings, storage, found=False)
    assert _scheme_put(api, pid, SCHEME_BYTES).status_code == 200
    cast("FastAPI", api.app).dependency_overrides[get_student_upload_repo] = lambda: (
        _ClaimsAfterTheStatusCheck(sm, pid)
    )

    resp = _scheme_put(api, pid, b"%PDF-1.4 refused")

    assert resp.status_code == 409
    assert storage.download(settings.storage.bucket, _scheme_key(sm, pid)) == SCHEME_BYTES


class _ParksTheSchemeWrite(FakeStorageBackend):
    """Holds the scheme write open until told to finish."""

    def __init__(self) -> None:
        super().__init__()
        self.started, self.release = threading.Event(), threading.Event()

    def upload(self, bucket: str, object_path: str, data: bytes, content_type: str | None) -> None:
        if object_path.endswith("mark_scheme.pdf"):
            self.started.set()
            assert self.release.wait(20)
        super().upload(bucket, object_path, data, content_type)


def test_a_run_claiming_the_paper_waits_for_a_scheme_write_in_flight(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, settings = pg_sessionmaker, _settings(tmp_path, key=False)
    storage = _ParksTheSchemeWrite()
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    api = _client(sm, student, settings, storage, found=False)
    answers: dict[str, Any] = {}

    def attach() -> None:
        answers["attach"] = _scheme_put(api, pid, SCHEME_BYTES).status_code

    def claim() -> None:
        answers["claim"] = StudentUploadRepository(sm).claim_run(
            pid, stale_after=MARKING_RUN_STALE_AFTER
        )

    attaching = threading.Thread(target=attach)
    claiming = threading.Thread(target=claim)
    attaching.start()
    claim_started = False
    try:
        assert storage.started.wait(20)
        claiming.start()
        claim_started = True
        claiming.join(1.0)
        assert claiming.is_alive(), "the claim must wait for the scheme write"
    finally:
        storage.release.set()
        attaching.join(20)
        if claim_started:
            claiming.join(20)

    assert answers["attach"] == 200
    assert answers["claim"] is not None
    # The run that claimed next finds the scheme the student attached.
    assert storage.download(settings.storage.bucket, _scheme_key(sm, pid)) == SCHEME_BYTES


# -- the attach answers off the event loop and does not read the scheme back (marking.py:508) -----


class _OnTheLoop(StudentUploadRepository):
    """Records whether each read ran on the event loop's thread."""

    def __init__(self, sm: sessionmaker[Session]) -> None:
        super().__init__(sm)
        self.on_loop: list[bool] = []

    def get_detail(self, **kwargs: Any) -> Any:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self.on_loop.append(False)
        else:
            self.on_loop.append(True)
        return super().get_detail(**kwargs)


class _CannotReadTheSchemeBack(FakeStorageBackend):
    """Reads of the scheme key fail once the scheme has been written."""

    def __init__(self) -> None:
        super().__init__()
        self._written = False

    def upload(self, bucket: str, object_path: str, data: bytes, content_type: str | None) -> None:
        super().upload(bucket, object_path, data, content_type)
        self._written = self._written or object_path.endswith("mark_scheme.pdf")

    def download(self, bucket: str, object_path: str, *, max_bytes: int | None = None) -> bytes:
        if self._written and object_path.endswith("mark_scheme.pdf"):
            raise RuntimeError("storage unavailable")
        return super().download(bucket, object_path, max_bytes=max_bytes)


def test_an_attached_scheme_is_reported_without_reading_it_back(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, settings = pg_sessionmaker, _settings(tmp_path, key=False)
    storage = _CannotReadTheSchemeBack()
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    api = _client(sm, student, settings, storage, found=False)

    resp = _scheme_put(api, pid, SCHEME_BYTES)

    assert resp.status_code == 200
    assert resp.json()["schemeSource"] == "own"


def test_the_attach_reads_the_upload_off_the_event_loop(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
) -> None:
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    _store_scan(sm, storage, settings, pid)
    repo = _OnTheLoop(sm)
    api = _client(sm, student, settings, storage, found=False)
    cast("FastAPI", api.app).dependency_overrides[get_student_upload_repo] = lambda: repo

    assert _scheme_put(api, pid, SCHEME_BYTES).status_code == 200

    assert repo.on_loop == [False, False]


# -- the crops are saved with the row they belong to (student.py:717, teacher.py:1059) -------------


def test_a_student_upload_saves_its_crops_in_the_insert(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later write that can fail would leave a paper an idempotent retry returns without crops."""

    def fail(*_a: object, **_k: object) -> None:
        raise RuntimeError("database fault")

    monkeypatch.setattr(StudentUploadRepository, "set_page_crops", fail, raising=False)
    sm, storage, settings = pg_sessionmaker, FakeStorageBackend(), _settings(tmp_path, key=False)
    api = _client(sm, seed_user(sm), settings, storage, found=False)
    headers = {"Idempotency-Key": "crops-key-0001"}
    request: dict[str, Any] = {
        "files": {"scan": ("scan.pdf", b"%PDF-1.4 fake", "application/pdf")},
        "data": {"crops": json.dumps(CROPS)},
        "headers": headers,
    }

    first = api.post("/api/student/uploads", **request)
    replay = api.post("/api/student/uploads", **request)

    assert first.status_code == 200, first.text
    assert replay.json() == first.json()
    with sm() as session:
        row = session.get(Upload, uuid.UUID(first.json()["paperId"]))
        assert row is not None and row.page_crops == CROPS and row.page_count == 2


def test_an_idempotent_replay_never_overwrites_the_winners_crops(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    repo = StudentUploadRepository(sm)
    student = str(seed_user(sm))
    winner, loser = uuid.uuid4(), uuid.uuid4()
    common: dict[str, Any] = {
        "user_id": student,
        "original_filename": "scan.pdf",
        "content_type": "application/pdf",
        "byte_size": 3,
        "idempotency_key": "replay-key-0001",
    }

    first = repo.create_upload(
        storage_path="a/scan.pdf", upload_id=winner, page_crops=CROPS[:1], **common
    )
    second = repo.create_upload(
        storage_path="b/scan.pdf", upload_id=loser, page_crops=CROPS, **common
    )

    assert first == winner and second == winner
    with sm() as session:
        row = session.get(Upload, winner)
        assert row is not None and row.page_crops == CROPS[:1] and row.page_count == 1
        assert session.get(Upload, loser) is None


def test_an_upload_without_crops_has_no_page_count_yet(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    pid = StudentUploadRepository(sm).create_upload(
        user_id=str(seed_user(sm)),
        storage_path="a/scan.pdf",
        original_filename="scan.pdf",
        content_type="application/pdf",
        byte_size=3,
        page_crops=[],
    )
    with sm() as session:
        row = session.get(Upload, pid)
        assert row is not None and row.page_crops is None and row.page_count is None


def test_a_teacher_upload_saves_its_crops_in_the_insert(
    bulk: Bulk,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lemely.db.teacher_paper_repo import TeacherPaperRepository

    def fail(*_a: object, **_k: object) -> None:
        raise RuntimeError("database fault")

    monkeypatch.setattr(TeacherPaperRepository, "set_page_crops", fail, raising=False)
    client = bulk.client(bulk.w.t1)

    resp = client.post(
        "/api/papers/upload",
        files={"scan": ("scan.pdf", PDF, "application/pdf")},
        data={"crops": json.dumps(CROPS)},
    )

    assert resp.status_code == 200, resp.text
    row = bulk.row(uuid.UUID(resp.json()["paperId"]))
    assert row.page_crops == CROPS
    assert bulk.started == [row.id]


def test_a_teacher_scan_named_like_the_scheme_is_stored_under_its_own_key(
    bulk: Bulk,  # noqa: F811
) -> None:
    client = bulk.client(bulk.w.t1)

    resp = client.post(
        "/api/papers/upload",
        files={
            "scan": ("mark_scheme.pdf", b"%PDF-1.4 the scan", "application/pdf"),
            "mark_scheme": ("own.pdf", SCHEME_BYTES, "application/pdf"),
        },
    )

    assert resp.status_code == 200, resp.text
    row = bulk.row(uuid.UUID(resp.json()["paperId"]))
    bucket = bulk.settings.storage.bucket
    assert row.storage_path != row.scheme_storage_path
    assert bulk.storage.download(bucket, row.storage_path) == b"%PDF-1.4 the scan"
    assert row.scheme_storage_path is not None
    assert bulk.storage.download(bucket, row.scheme_storage_path) == SCHEME_BYTES


# -- the result and the terminal status commit together, fenced on the run (student.py:1253) -------


def _claimed(sm: sessionmaker[Session], pid: uuid.UUID) -> int:
    attempt = StudentUploadRepository(sm).claim_run(pid, stale_after=MARKING_RUN_STALE_AFTER)
    assert attempt is not None
    return attempt


def _status(sm: sessionmaker[Session], pid: uuid.UUID) -> UploadStatus:
    with sm() as session:
        return session.get(Upload, pid).status  # type: ignore[union-attr]


def _persist(
    sm: sessionmaker[Session], student: uuid.UUID, pid: uuid.UUID, **kwargs: Any
) -> uuid.UUID:
    from lemely.db.attempt_repo import AttemptRepository
    from tests.test_attempt_repo import _report

    return AttemptRepository(sm).persist_correction(
        user_id=str(student), report=_report(), upload_id=pid, **kwargs
    )


def _attempts(sm: sessionmaker[Session], pid: uuid.UUID) -> int:
    from lemely.db.models.attempts import Attempt

    with sm() as session:
        count = session.scalar(
            sa.select(sa.func.count()).select_from(Attempt).where(Attempt.upload_id == pid)
        )
        assert count is not None
        return count


def test_the_result_and_the_complete_status_commit_together(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    attempt = _claimed(sm, pid)

    _persist(sm, student, pid, run_attempt=attempt, complete_upload=True)

    assert _attempts(sm, pid) == 1
    assert _status(sm, pid) is UploadStatus.complete


def test_a_superseded_run_saves_neither_a_result_nor_a_status(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    from lemely.db.attempt_repo import RunSupersededError

    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student)
    stale = _claimed(sm, pid)
    _age(sm, pid, MARKING_RUN_STALE_AFTER + timedelta(minutes=1))
    assert _claimed(sm, pid) == stale + 1  # the retry claims the paper

    with pytest.raises(RunSupersededError):
        _persist(sm, student, pid, run_attempt=stale, complete_upload=True)

    assert _attempts(sm, pid) == 0
    assert _status(sm, pid) is UploadStatus.processing  # the retry's, untouched


def test_a_result_saved_without_the_flag_leaves_the_status_alone(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    student = seed_user(sm)
    pid = seed_upload(sm, student, status=UploadStatus.processing)

    _persist(sm, student, pid)

    assert _status(sm, pid) is UploadStatus.processing


def test_the_complete_flag_needs_an_upload() -> None:
    from lemely.db.attempt_repo import AttemptRepository
    from tests.test_attempt_repo import _report

    with pytest.raises(ValueError, match="upload_id"):
        AttemptRepository(None).persist_correction(  # type: ignore[arg-type]
            user_id=str(uuid.uuid4()), report=_report(), complete_upload=True
        )


# -- the PDF download goes by the scan's bytes, not its stored type (marking_progress.py:327) ----


def test_a_png_stored_with_a_pdf_type_is_converted_not_returned_as_it_is(
    sandboxed: None,  # noqa: F811
) -> None:
    out = scan_bytes_as_pdf(_png(), "application/pdf", 10**6)
    assert out.startswith(b"%PDF")


def test_a_png_containing_a_pdf_marker_is_converted(sandboxed: None) -> None:  # noqa: F811
    data = _png() + b"%PDF-1.7 trailing data"
    assert b"%PDF-" in data[:1024]
    assert scan_bytes_as_pdf(data, "application/pdf", 10**6).startswith(b"%PDF-")


def test_a_pdf_with_a_leading_newline_still_passes_through_under_its_pdf_type() -> None:
    body = b"\n%PDF-1.7 body"
    assert scan_bytes_as_pdf(body, "application/pdf", 1) == body
