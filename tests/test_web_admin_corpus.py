"""Corpus uploads: browser → quarantine → verified → immutable object (Task 9).

The service runs against a throwaway Postgres (``tests/reference_admin_db.py``)
and an in-memory corpus store. Finalize and the publish-time dataset check share
one store: the registry's corpus dataset is pointed at the same fake.
"""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
import uuid
import zipfile
from collections.abc import Callable, Generator, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, BinaryIO

import pymupdf
import pytest
import sqlalchemy as sa
import structlog
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from lemely.auth.tokens import mint_access_token
from lemely.db.models.enums import Role
from lemely.io.corpus_verify import REJECT_MESSAGES
from lemely.io.storage import ObjectStat
from lemely.io.storage_local import LocalCorpusStore
from lemely.reference_admin import uploads
from lemely.reference_admin.datasets.corpus_files import CorpusFilesDataset, object_path
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.limits import CORPUS_FILE_MAX_BYTES
from lemely.reference_admin.registry import REGISTRY
from lemely.runtime import sandbox
from lemely.runtime.config import Settings
from lemely.runtime.errors import ExternalServiceError
from lemely.web.app import create_app
from lemely.web.deps import get_corpus_store, get_device_registry, get_settings, get_user_mirror
from lemely.web.routers import admin_corpus
from tests.auth_fakes import FakeDeviceRegistry, FakeUserMirror
from tests.reference_admin_db import audit_rows, engine, make_admin, sm  # noqa: F401
from tests.sandbox_fixtures import in_process_sandbox  # noqa: F401
from tests.storage_fakes import FakeCorpusStore

PREFIX = "/api/admin/reference"
PDF = "application/pdf"
FILENAME = "0625_s23_qp_11.pdf"


def pdf_bytes(pages: int = 1, text: str = "Lemely") -> bytes:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page().insert_text((72, 72), text)
    data: bytes = doc.tobytes()
    doc.close()
    return data


GOOD = pdf_bytes(1, "good")
GOOD_SHA = hashlib.sha256(GOOD).hexdigest()
# Same size as GOOD, other bytes. Built from GOOD rather than rendered again: a second
# pymupdf render is not guaranteed to come out the same length, and these tests need the size
# check to pass so the hash check is the one that refuses.
SAME_SIZE_OTHER = GOOD[:-1] + bytes([GOOD[-1] ^ 1])


class HookStore(FakeCorpusStore):
    """The fake with optional hooks ``before_<op>`` / ``after_<op>`` and a call log."""

    def __init__(self) -> None:
        super().__init__()
        self.hooks: dict[str, Callable[..., None]] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.promote_timeouts: list[float | None] = []

    def _hook(self, name: str, *args: Any) -> None:
        if (hook := self.hooks.get(name)) is not None:
            hook(*args)

    def start_upload(self, path: str, *, size: int, content_type: str, origin: str | None) -> str:
        self._hook("before_start_upload", path)
        return super().start_upload(path, size=size, content_type=content_type, origin=origin)

    def stat(self, path: str, *, area: Any = "uploads") -> ObjectStat | None:
        self.calls.append(("stat", area, path))
        self._hook("before_stat", path, area)
        found = super().stat(path, area=area)
        self._hook("after_stat", path, area)
        return found

    def download_to(
        self, path: str, dest: BinaryIO, *, generation: int, max_bytes: int, area: Any = "uploads"
    ) -> str:
        self.calls.append(("download_to", area, path))
        self._hook("before_download_to", path, area)
        return super().download_to(
            path, dest, generation=generation, max_bytes=max_bytes, area=area
        )

    def promote(
        self, src: str, dest: str, *, generation: int, timeout: float | None = None
    ) -> bool:
        self.calls.append(("promote", "uploads", src))
        self.promote_timeouts.append(timeout)
        self._hook("before_promote", src, dest)
        done = super().promote(src, dest, generation=generation, timeout=timeout)
        self._hook("after_promote", src, dest)
        return done

    def discard(self, path: str, *, generation: int) -> None:
        self.calls.append(("discard", "uploads", path))
        self._hook("before_discard", path)
        super().discard(path, generation=generation)

    def corpus(self, sha256: str) -> bytes | None:
        found = self.objects.get(("corpus", object_path(sha256)))
        return None if found is None else found[1]

    def upload(self, path: str) -> bytes | None:
        found = self.objects.get(("uploads", path))
        return None if found is None else found[1]


@pytest.fixture(autouse=True)
def _finalize_slot_free() -> Iterator[None]:
    """A test whose step outlives the budget keeps the slot until the step returns
    (by design); the next test starts once it has."""
    yield
    if uploads._FINALIZE_LOCK.acquire(timeout=30):
        uploads._FINALIZE_LOCK.release()


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch, in_process_sandbox: None) -> HookStore:  # noqa: F811
    fake = HookStore()
    monkeypatch.setitem(REGISTRY, "corpus_files", CorpusFilesDataset(store=lambda: fake))
    return fake


@pytest.fixture
def admin(sm: sessionmaker[Session]) -> uuid.UUID:  # noqa: F811
    return make_admin(sm, "admin@example.com")


def start(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
    data: bytes = GOOD,
    *,
    content_type: str = PDF,
    sha256: str | None = None,
    size: int | None = None,
    write: bool = True,
) -> uuid.UUID:
    result = uploads.create_upload(
        sm,
        store,
        admin_id=admin,
        sha256=sha256 or hashlib.sha256(data).hexdigest(),
        size=len(data) if size is None else size,
        filename=FILENAME,
        content_type=content_type,
    )
    assert result["status"] == "upload"
    upload_id = uuid.UUID(str(result["uploadId"]))
    if write:
        store.write_upload(str(upload_id), io.BytesIO(data), max_bytes=len(data))
    return upload_id


def finalize(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
    upload_id: uuid.UUID,
    **over: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {"kind": "question_paper", "paper": None, "source_url": None}
    body.update(over)
    return uploads.finalize_upload(sm, store, upload_id=upload_id, admin_id=admin, **body)


def refused(call: Callable[[], object]) -> AdminError:
    with pytest.raises(AdminError) as caught:
        call()
    return caught.value


def row(sm: sessionmaker[Session], upload_id: uuid.UUID) -> dict[str, Any]:  # noqa: F811
    with sm() as s:
        return dict(
            s.execute(sa.text("SELECT * FROM corpus_uploads WHERE id = :i"), {"i": upload_id})
            .mappings()
            .one()
        )


def drafts(sm: sessionmaker[Session]) -> list[dict[str, Any]]:  # noqa: F811
    with sm() as s:
        return [
            dict(r)
            for r in s.execute(
                sa.text("SELECT id, upload_id, status, payload FROM reference_drafts")
            ).mappings()
        ]


def set_row(sm: sessionmaker[Session], upload_id: uuid.UUID, sql: str) -> None:  # noqa: F811
    with sm.begin() as s:
        statement = f"UPDATE corpus_uploads SET {sql} WHERE id = :i"  # noqa: S608 - test literals
        s.execute(sa.text(statement), {"i": upload_id})


# -- create ----------------------------------------------------------------------


def test_create_starts_one_session_and_an_open_row(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    result = uploads.create_upload(
        sm,
        store,
        admin_id=admin,
        sha256=GOOD_SHA,
        size=len(GOOD),
        filename=FILENAME,
        content_type=PDF,
    )
    upload_id = str(result["uploadId"])
    assert result["status"] == "upload"
    assert result["uploadUrl"] == store.start_upload(
        upload_id, size=1, content_type=PDF, origin=None
    )
    assert store.sessions[0] == {
        "path": upload_id,
        "size": len(GOOD),
        "content_type": PDF,
        "origin": uploads.UPLOAD_ORIGIN,
    }
    stored = row(sm, uuid.UUID(upload_id))
    assert stored["status"] == "open"
    assert stored["object_path"] == upload_id
    assert stored["created_by"] == admin
    left = (stored["expires_at"] - stored["created_at"]).total_seconds()
    assert 86_000 < left <= 86_400
    assert result["expiresAt"] == stored["expires_at"].isoformat()


@pytest.mark.parametrize(
    ("over", "field"),
    [
        ({"sha256": "AB" * 32}, "sha256"),
        ({"sha256": "ab" * 31}, "sha256"),
        ({"size": 0}, "bytes"),
        ({"size": CORPUS_FILE_MAX_BYTES + 1}, "bytes"),
        ({"content_type": "application/x-msdownload"}, "contentType"),
        ({"content_type": "image/gif"}, "contentType"),
        ({"filename": ""}, "filename"),
        ({"filename": "a\x00b.pdf"}, "filename"),
        ({"filename": "a\nb.pdf"}, "filename"),
        ({"filename": "x" * 256}, "filename"),
    ],
)
def test_create_refuses_a_bad_declaration(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
    over: dict[str, Any],
    field: str,
) -> None:
    args: dict[str, Any] = {
        "sha256": GOOD_SHA,
        "size": len(GOOD),
        "filename": FILENAME,
        "content_type": PDF,
    }
    args.update(over)
    error = refused(lambda: uploads.create_upload(sm, store, admin_id=admin, **args))
    assert error.status == 422
    assert [i["field"] for i in error.detail["issues"]] == [field]
    assert store.sessions == []
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM corpus_uploads")).scalar_one() == 0


def test_create_outage_is_retryable_and_leaves_no_row(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    def down(*_: object) -> None:
        raise ExternalServiceError("bucket secret-bucket unreachable")

    store.hooks["before_start_upload"] = down
    error = refused(lambda: start(sm, store, admin, write=False))
    assert (error.status, error.code) == (503, "busy_retry")
    assert "secret-bucket" not in json.dumps(error.detail)
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM corpus_uploads")).scalar_one() == 0


def _a_zip() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("qp.pdf", GOOD)
    return out.getvalue()


def test_create_refuses_a_zip_before_any_storage_call(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    data = _a_zip()
    error = refused(
        lambda: uploads.create_upload(
            sm,
            store,
            admin_id=admin,
            sha256=hashlib.sha256(data).hexdigest(),
            size=len(data),
            filename="papers.zip",
            content_type="application/zip",
        )
    )
    assert (error.status, error.code, error.detail["reason"]) == (
        422,
        "invalid",
        "zip_not_accepted",
    )
    assert [(i["field"], i["message"]) for i in error.detail["issues"]] == [
        ("contentType", REJECT_MESSAGES["zip_not_accepted"])
    ]
    assert (store.sessions, store.calls) == ([], [])
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM corpus_uploads")).scalar_one() == 0


@pytest.mark.parametrize("declared", [PDF, "image/png", "image/jpeg", "text/csv", "audio/mpeg"])
def test_finalize_refuses_zip_bytes_whatever_was_declared(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
    declared: str,
) -> None:
    upload_id = start(sm, store, admin, _a_zip(), content_type=declared)
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.detail["reason"]) == (422, "zip_not_accepted")
    assert row(sm, upload_id)["status"] == "rejected"
    assert not [c for c in store.calls if c[0] == "promote"]


# -- finalize: the good path -----------------------------------------------------


def test_finalize_verifies_promotes_drafts_and_audits(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    draft = finalize(sm, store, admin, upload_id, source_url="https://example.org/qp.pdf")

    assert draft["uploadId"] == str(upload_id)
    assert draft["dataset"] == "corpus_files"
    assert draft["key"] == {"sha256": GOOD_SHA}
    assert draft["payload"] == {
        "sha256": GOOD_SHA,
        "kind": "question_paper",
        "paper": None,
        "sourceUrl": "https://example.org/qp.pdf",
        "filename": FILENAME,
        "contentType": PDF,
        "bytes": len(GOOD),
        "pages": 1,
    }
    stored = row(sm, upload_id)
    assert stored["status"] == "verified"
    assert stored["facts"] == {"pages": 1}
    assert stored["lease_until"] is None
    assert stored["generation"] is not None
    assert store.corpus(GOOD_SHA) == GOOD
    assert store.upload(str(upload_id)) is None  # the quarantine copy is discarded
    with sm() as s:
        audits = audit_rows(s)
    corpus_audit = [a for a in audits if a["action"] == "reference.corpus_upload"]
    assert len(corpus_audit) == 1
    assert corpus_audit[0]["target_id"] == upload_id
    assert corpus_audit[0]["after"]["sha256"] == GOOD_SHA
    assert "idempotency_key" not in corpus_audit[0]["after"]
    assert object_path(GOOD_SHA) not in json.dumps(corpus_audit[0]["after"])
    assert [a["action"] for a in audits].count("reference.draft") == 1


def test_finalize_again_returns_the_same_draft_without_storage(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    first = finalize(sm, store, admin, upload_id)
    store.calls.clear()
    assert finalize(sm, store, admin, upload_id) == first
    assert store.calls == []
    assert len(drafts(sm)) == 1


def test_a_discard_failure_after_commit_is_only_logged(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    def down(*_: object) -> None:
        raise ExternalServiceError("bucket secret-bucket unreachable")

    store.hooks["before_discard"] = down
    upload_id = start(sm, store, admin)
    with structlog.testing.capture_logs() as logs:
        draft = finalize(sm, store, admin, upload_id)
    assert draft["uploadId"] == str(upload_id)
    assert row(sm, upload_id)["status"] == "verified"
    assert "secret-bucket" not in json.dumps(logs, default=str)
    assert any(entry["event"] == "corpus_upload_discard_failed" for entry in logs)


# -- finalize: who, when ---------------------------------------------------------


def test_other_admins_attempt_is_404(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    other = make_admin(sm, "other@example.com")
    store.calls.clear()
    error = refused(lambda: finalize(sm, store, other, upload_id))
    assert (error.status, error.code) == (404, "not_found")
    assert store.calls == []
    assert row(sm, upload_id)["status"] == "open"


def test_unknown_attempt_is_404(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    error = refused(lambda: finalize(sm, store, admin, uuid.uuid4()))
    assert (error.status, error.code) == (404, "not_found")


def test_an_expired_attempt_is_404_and_marked_expired(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    set_row(sm, upload_id, "expires_at = now() - interval '1 second'")
    store.calls.clear()
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (404, "not_found")
    assert row(sm, upload_id)["status"] == "expired"
    assert store.calls == []


def test_a_live_lease_is_busy_retry(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    set_row(sm, upload_id, "status = 'verifying', lease_until = now() + interval '1 minute'")
    store.calls.clear()
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (409, "busy_retry")
    assert store.calls == []


def test_expired_lease_is_taken_over(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    set_row(sm, upload_id, "status = 'verifying', lease_until = now() - interval '1 second'")
    draft = finalize(sm, store, admin, upload_id)
    assert draft["uploadId"] == str(upload_id)
    assert row(sm, upload_id)["status"] == "verified"


def test_a_stale_holder_cannot_record(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)

    def taken_over(*_: object) -> None:
        set_row(sm, upload_id, "lease_until = now() + interval '10 minutes'")

    store.hooks["before_download_to"] = taken_over
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (409, "busy_retry")
    stored = row(sm, upload_id)
    assert stored["status"] == "verifying"  # the new holder's, untouched
    assert drafts(sm) == []
    with sm() as s:
        assert [a for a in audit_rows(s) if a["action"] == "reference.corpus_upload"] == []
    assert store.upload(str(upload_id)) == GOOD


def test_the_process_lock_answers_busy_retry(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    monkeypatch.setattr(uploads, "PROCESS_LOCK_WAIT_SECONDS", 0.05)
    assert uploads._FINALIZE_LOCK.acquire(timeout=1)
    try:
        error = refused(lambda: finalize(sm, store, admin, upload_id))
    finally:
        uploads._FINALIZE_LOCK.release()
    assert (error.status, error.code) == (409, "busy_retry")
    assert row(sm, upload_id)["status"] == "open"


def test_concurrent_finalize_creates_one_draft(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    """Two processes (no shared lock), two real connections: one claim wins."""

    class NoLock:
        def acquire(self, timeout: float = -1) -> bool:
            return True

        def release(self) -> None:
            pass

    monkeypatch.setattr(uploads, "_FINALIZE_LOCK", NoLock())
    upload_id = start(sm, store, admin)
    store.hooks["before_download_to"] = lambda *_: time.sleep(0.3)
    barrier = threading.Barrier(2)
    results: list[object] = []

    def run() -> None:
        barrier.wait()
        try:
            results.append(finalize(sm, store, admin, upload_id))
        except AdminError as exc:
            results.append(exc.code)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    # One caller verifies. The other, by timing alone, either finds the attempt held
    # (busy_retry) or, if it arrives after the whole run, replays that same draft.
    (made,) = drafts(sm)
    assert len(results) == 2
    for result in results:
        assert result == "busy_retry" or (
            isinstance(result, dict) and result["id"] == str(made["id"])
        )
    assert any(isinstance(r, dict) for r in results)
    with sm() as s:
        actions = [a["action"] for a in audit_rows(s)]
    assert actions.count("reference.corpus_upload") == 1


def test_the_budget_returns_the_attempt_to_open(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    monkeypatch.setattr(uploads, "FINALIZE_BUDGET_SECONDS", 0.5)
    store.hooks["before_download_to"] = lambda *_: time.sleep(2)
    started = time.monotonic()
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert time.monotonic() - started < 1.5
    assert (error.status, error.code) == (503, "busy_retry")
    stored = row(sm, upload_id)
    assert (stored["status"], stored["lease_until"]) == ("open", None)


def test_an_abandoned_step_keeps_the_slot_and_its_scratch_until_it_exits(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    """At the budget the request answers 503, but a download in flight cannot be stopped:
    the process slot and the file it writes stay with it until it returns."""
    first = start(sm, store, admin)
    second = start(sm, store, admin)
    monkeypatch.setattr(uploads, "FINALIZE_BUDGET_SECONDS", 0.5)
    monkeypatch.setattr(uploads, "PROCESS_LOCK_WAIT_SECONDS", 0.05)
    go, done = threading.Event(), threading.Event()
    outcome: list[object] = []
    real = store.download_to

    def held(path: str, dest: BinaryIO, **kwargs: Any) -> str:
        go.wait(10)
        try:
            digest = real(path, dest, **kwargs)
            dest.flush()
            outcome.append((digest, Path(dest.name).stat().st_size))
            return digest
        except BaseException as exc:
            outcome.append(exc)
            raise
        finally:
            outcome.append(Path(dest.name).parent)
            done.set()

    monkeypatch.setattr(store, "download_to", held)
    try:
        error = refused(lambda: finalize(sm, store, admin, first))
        assert (error.status, error.code) == (503, "busy_retry")
        busy = refused(lambda: finalize(sm, store, admin, second))
        assert (busy.status, busy.code) == (409, "busy_retry")
    finally:
        go.set()
        assert done.wait(10)
    assert outcome[0] == (GOOD_SHA, len(GOOD))
    scratch = outcome[1]
    assert isinstance(scratch, Path)
    for _ in range(500):  # the slot and the scratch go once the step has returned
        if not uploads._FINALIZE_LOCK.locked() and not scratch.exists():
            break
        time.sleep(0.01)
    assert not uploads._FINALIZE_LOCK.locked()
    assert not scratch.exists()
    monkeypatch.setattr(uploads, "FINALIZE_BUDGET_SECONDS", 30.0)
    assert finalize(sm, store, admin, second)["uploadId"] == str(second)


# -- finalize: rejections --------------------------------------------------------


def test_a_wrong_size_is_rejected_and_that_generation_discarded(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin, write=False, size=len(GOOD) + 1)
    store.write_upload(str(upload_id), io.BytesIO(GOOD), max_bytes=len(GOOD))
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code, error.detail["reason"]) == (422, "invalid", "size_mismatch")
    assert row(sm, upload_id)["status"] == "rejected"
    assert store.upload(str(upload_id)) is None
    assert store.corpus(GOOD_SHA) is None


def test_a_hash_mismatch_is_rejected(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    # Same size, other bytes. Not a second ``pdf_bytes``: MuPDF writes its random /ID as
    # hex or as an escaped string, so two fresh PDFs can differ in length now and then.
    other = GOOD.replace(b"% Written by", b"% written by", 1)
    assert len(other) == len(GOOD) and other != GOOD
    upload_id = start(sm, store, admin, write=False)
    store.write_upload(str(upload_id), io.BytesIO(other), max_bytes=len(other))
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.detail["reason"]) == (422, "hash_mismatch")
    assert row(sm, upload_id)["status"] == "rejected"
    assert store.upload(str(upload_id)) is None
    assert store.corpus(GOOD_SHA) is None


def test_a_failed_check_is_rejected_and_answers_the_same_again(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin, content_type="image/png")  # a PDF named .png
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.detail["reason"]) == (422, "type_mismatch")
    assert row(sm, upload_id)["error"] == "type_mismatch"
    store.calls.clear()
    again = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (again.status, again.detail) == (422, error.detail)
    assert store.calls == []
    assert store.corpus(GOOD_SHA) is None


def test_a_missing_upload_is_upload_incomplete(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin, write=False)
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (409, "upload_incomplete")
    stored = row(sm, upload_id)
    assert (stored["status"], stored["lease_until"]) == ("open", None)


# -- finalize: generations, outages, conflicts -----------------------------------


def test_object_replaced_between_stat_and_download(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    evil = SAME_SIZE_OTHER

    def swap(path: str, area: str) -> None:
        store.hooks.pop("after_stat")
        store.replace_upload(path, evil)

    store.hooks["after_stat"] = swap
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (503, "busy_retry")
    assert row(sm, upload_id)["status"] == "open"
    assert store.corpus(GOOD_SHA) is None
    # The retry reads the new generation, whose bytes are not the declared ones.
    assert refused(lambda: finalize(sm, store, admin, upload_id)).detail["reason"] == (
        "hash_mismatch"
    )
    assert store.corpus(GOOD_SHA) is None


def test_object_replaced_before_promote(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    store.hooks["before_promote"] = lambda src, dest: store.replace_upload(src, pdf_bytes(1, "x"))
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (503, "busy_retry")
    assert row(sm, upload_id)["status"] == "open"
    assert store.corpus(GOOD_SHA) is None


@pytest.mark.parametrize("hook", ["before_stat", "before_download_to", "before_promote"])
def test_a_storage_outage_is_retryable(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
    hook: str,
) -> None:
    upload_id = start(sm, store, admin)

    def down(*_: object) -> None:
        raise ExternalServiceError("bucket secret-bucket unreachable")

    store.hooks[hook] = down
    with structlog.testing.capture_logs() as logs:
        error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (503, "busy_retry")
    assert row(sm, upload_id)["status"] == "open"
    assert store.upload(str(upload_id)) == GOOD
    assert "secret-bucket" not in json.dumps(logs, default=str) + json.dumps(error.detail)
    store.hooks.clear()
    assert finalize(sm, store, admin, upload_id)["uploadId"] == str(upload_id)


def test_sandbox_timeout_is_retryable(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    real = uploads.verify_file

    def timed_out(*_: object, **__: object) -> object:
        raise sandbox.SandboxTimeout("worker gave no answer", "timeout")

    monkeypatch.setattr(uploads, "verify_file", timed_out)
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (503, "busy_retry")
    stored = row(sm, upload_id)
    assert (stored["status"], stored["error"]) == ("open", None)
    assert store.upload(str(upload_id)) == GOOD
    monkeypatch.setattr(uploads, "verify_file", real)
    assert finalize(sm, store, admin, upload_id)["uploadId"] == str(upload_id)


def test_the_verify_timeout_never_outlives_the_budget(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    seen: list[float] = []
    real = uploads.verify_file

    def spy(path: object, *, content_type: str, timeout: float) -> object:
        seen.append(timeout)
        return real(path, content_type=content_type, timeout=timeout)  # type: ignore[arg-type]

    monkeypatch.setattr(uploads, "verify_file", spy)
    monkeypatch.setattr(uploads, "FINALIZE_BUDGET_SECONDS", 30.0)
    finalize(sm, store, admin, upload_id)
    assert 0 < seen[0] <= 30.0


def test_bad_attempt_never_deletes_the_good_canonical_object(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    first = start(sm, store, admin)
    finalize(sm, store, admin, first)
    assert store.corpus(GOOD_SHA) == GOOD
    # A second attempt claiming the same SHA-256 but carrying other bytes.
    with sm.begin() as s:
        s.execute(sa.text("UPDATE corpus_uploads SET status = 'rejected'"))  # no "exists" shortcut
    second = start(sm, store, admin, write=False)
    store.write_upload(str(second), io.BytesIO(SAME_SIZE_OTHER), max_bytes=len(GOOD))
    assert refused(lambda: finalize(sm, store, admin, second)).status == 422
    assert store.corpus(GOOD_SHA) == GOOD
    assert all(call[1] == "uploads" for call in store.calls if call[0] == "discard")


@pytest.mark.parametrize("squatter", ["same_size", "other_size"])
def test_a_different_existing_object_is_object_conflict(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
    squatter: str,
) -> None:
    bad = SAME_SIZE_OTHER if squatter == "same_size" else GOOD + b"\n"
    store._put("corpus", object_path(GOOD_SHA), bad)
    upload_id = start(sm, store, admin)
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (409, "object_conflict")
    assert store.corpus(GOOD_SHA) == bad  # nothing deleted, nothing replaced
    assert store.upload(str(upload_id)) == GOOD
    assert row(sm, upload_id)["status"] == "open"
    assert drafts(sm) == []


def test_an_identical_existing_object_is_rehashed_and_accepted(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    store._put("corpus", object_path(GOOD_SHA), GOOD)
    upload_id = start(sm, store, admin)
    finalize(sm, store, admin, upload_id)
    assert ("download_to", "corpus", object_path(GOOD_SHA)) in store.calls
    assert row(sm, upload_id)["status"] == "verified"


def test_crash_after_promote_then_retry_succeeds(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    # A lost response after the copy: the attempt goes back to open, the copy stays.
    upload_id = start(sm, store, admin)

    def lost(*_: object) -> None:
        raise ExternalServiceError("connection reset")

    store.hooks["after_promote"] = lost
    assert refused(lambda: finalize(sm, store, admin, upload_id)).status == 503
    assert store.corpus(GOOD_SHA) == GOOD
    store.hooks.clear()
    # A process that died after the copy: its lease runs out and a retry takes over.
    set_row(sm, upload_id, "status = 'verifying', lease_until = now() - interval '1 second'")
    draft = finalize(sm, store, admin, upload_id)
    assert draft["uploadId"] == str(upload_id)
    assert store.corpus(GOOD_SHA) == GOOD
    assert len(drafts(sm)) == 1


def test_a_refused_draft_keeps_the_attempt_verified(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    paper = {
        "board": "caie",
        "subjectCode": "0606",
        "sessionMonth": "may_june",
        "sessionYear": 2031,
        "paperNumber": 1,
        "paperVariant": 1,
    }
    error = refused(lambda: finalize(sm, store, admin, upload_id, paper=paper))
    assert (error.status, error.code) == (422, "invalid")
    assert row(sm, upload_id)["status"] == "verified"
    assert drafts(sm) == []
    store.calls.clear()
    draft = finalize(sm, store, admin, upload_id)
    assert draft["uploadId"] == str(upload_id)
    assert not any(call[0] in {"download_to", "promote"} for call in store.calls)


# -- exists ----------------------------------------------------------------------


def test_exists_copies_the_verified_facts(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    first = start(sm, store, admin)
    finalize(sm, store, admin, first)
    result = uploads.create_upload(
        sm,
        store,
        admin_id=admin,
        sha256=GOOD_SHA,
        size=len(GOOD),
        filename="again.pdf",
        content_type=PDF,
    )
    assert set(result) == {"status", "uploadId"}
    assert result["status"] == "exists"
    copy = row(sm, uuid.UUID(str(result["uploadId"])))
    assert (copy["status"], copy["facts"], copy["content_type"]) == ("verified", {"pages": 1}, PDF)
    assert copy["filename"] == "again.pdf"
    assert len(store.sessions) == 1
    with sm() as s:
        actions = [a["action"] for a in audit_rows(s)]
    assert actions.count("reference.corpus_upload") == 2
    # Its finalize names the pending draft of the same bytes.
    error = refused(lambda: finalize(sm, store, admin, uuid.UUID(str(result["uploadId"]))))
    assert error.code == "draft_exists"


def test_exists_needs_the_object(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    first = start(sm, store, admin)
    finalize(sm, store, admin, first)
    del store.objects[("corpus", object_path(GOOD_SHA))]
    assert start(sm, store, admin, write=False)  # a new upload session


def test_exists_with_another_size_is_refused(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    first = start(sm, store, admin)
    finalize(sm, store, admin, first)
    error = refused(
        lambda: uploads.create_upload(
            sm,
            store,
            admin_id=admin,
            sha256=GOOD_SHA,
            size=len(GOOD) + 1,
            filename=FILENAME,
            content_type=PDF,
        )
    )
    assert error.status == 422
    assert [i["field"] for i in error.detail["issues"]] == ["bytes"]


# -- HTTP ------------------------------------------------------------------------


class Http:
    def __init__(
        self,
        client: TestClient,
        settings: Settings,
        mirror: FakeUserMirror,
        devices: FakeDeviceRegistry,
    ) -> None:
        self.client, self.settings, self.mirror, self.devices = client, settings, mirror, devices

    def bearer(self, user: uuid.UUID, role: Role = Role.platform_admin) -> dict[str, str]:
        self.mirror.upsert(user, email=f"{user}@example.com", role=role)
        sid = self.devices.register_login(
            user, allow_platform_admin=role is Role.platform_admin
        ).session_id
        token = mint_access_token(
            user_id=str(user),
            settings=self.settings,
            app_role=role.value,
            provider="email",
            session_id=sid,
        )
        return {"Authorization": f"Bearer {token}"}


def _http(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    *,
    environment: str,
    backend: str = "local",
) -> Generator[Http]:
    monkeypatch.delenv("K_SERVICE", raising=False)
    settings = Settings.model_validate(
        {
            "environment": environment,
            "supabase": {"jwt_secret": "a" * 48},
            "storage": {"backend": backend},
        }
    )
    mirror = FakeUserMirror()
    devices = FakeDeviceRegistry(mirror)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_user_mirror] = lambda: mirror
    app.dependency_overrides[get_device_registry] = lambda: devices
    app.dependency_overrides[get_corpus_store] = lambda: store
    app.dependency_overrides[admin_corpus.corpus_sessions] = lambda: sm
    with TestClient(app) as client:
        yield Http(client, settings, mirror, devices)


@pytest.fixture
def staging(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
) -> Iterator[Http]:
    yield from _http(monkeypatch, sm, store, environment="staging")


@pytest.fixture
def production(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
) -> Iterator[Http]:
    yield from _http(monkeypatch, sm, store, environment="production")


def _create_body(data: bytes = GOOD) -> dict[str, Any]:
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "filename": FILENAME,
        "contentType": PDF,
    }


def _corpus_row(sm: sessionmaker[Session], admin: uuid.UUID) -> None:  # noqa: F811
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO corpus_files (sha256, kind, filename, content_type, bytes, pages, "
                "uploaded_by, origin) VALUES (:s, 'other', :f, :t, :b, 1, :u, 'admin')"
            ),
            {"s": GOOD_SHA, "f": FILENAME, "t": PDF, "b": len(GOOD), "u": admin},
        )


def test_link_works_in_production_and_start_does_not(
    production: Http,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    _corpus_row(sm, admin)
    store._put("corpus", object_path(GOOD_SHA), GOOD)
    headers = production.bearer(admin)
    link = production.client.get(f"{PREFIX}/corpus_files/{GOOD_SHA}/link", headers=headers)
    assert link.status_code == 200, link.text
    assert link.json() == {
        "url": store.signed_read(object_path(GOOD_SHA), filename=FILENAME, content_type=PDF),
        "expiresInSeconds": 300,
    }
    assert "no-store" in link.headers["cache-control"]
    started = production.client.post(
        f"{PREFIX}/corpus_files/uploads", json=_create_body(), headers=headers
    )
    assert (started.status_code, started.json()) == (409, {"detail": {"code": "edit_in_staging"}})
    assert store.sessions == []
    upload_id = uuid.uuid4()
    for method, path in (
        ("POST", f"{PREFIX}/corpus_files/uploads/{upload_id}/finalize"),
        ("PUT", f"{PREFIX}/corpus_files/uploads/{upload_id}/content"),
    ):
        response = production.client.request(method, path, content=b"{}", headers=headers)
        assert response.json() == {"detail": {"code": "edit_in_staging"}}


def test_a_link_needs_a_live_row(
    production: Http,
    admin: uuid.UUID,
) -> None:
    headers = production.bearer(admin)
    for sha in (GOOD_SHA, "not-a-sha"):
        response = production.client.get(f"{PREFIX}/corpus_files/{sha}/link", headers=headers)
        assert (response.status_code, response.json()) == (404, {"detail": {"code": "not_found"}})


def test_writes_are_judged_auth_then_role_then_environment_before_the_body(
    production: Http,
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    url = f"{PREFIX}/corpus_files/uploads"
    assert production.client.post(url, content=b"not json").status_code == 401
    student = production.bearer(uuid.uuid4(), Role.student)
    assert production.client.post(url, content=b"not json", headers=student).status_code == 403
    response = production.client.post(url, content=b"x" * 100_000, headers=production.bearer(admin))
    assert (response.status_code, response.json()) == (409, {"detail": {"code": "edit_in_staging"}})


class ReceiveSpy:
    """ASGI wrapper that counts the request body bytes the app pulled through ``receive``."""

    def __init__(self, app: Any) -> None:
        self.app, self.read = app, 0

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        async def spied() -> Any:
            message = await receive()
            if message["type"] == "http.request":
                self.read += len(message.get("body", b""))
            return message

        await self.app(scope, spied, send)


def _writes(upload_id: uuid.UUID) -> list[tuple[str, str]]:
    return [
        ("POST", f"{PREFIX}/corpus_files/uploads"),
        ("POST", f"{PREFIX}/corpus_files/uploads/{upload_id}/finalize"),
        ("PUT", f"{PREFIX}/corpus_files/uploads/{upload_id}/content"),
    ]


def test_a_refused_write_never_reads_its_body(production: Http, admin: uuid.UUID) -> None:
    """401, 403 and 409 edit_in_staging are decided before a byte of the body is read."""
    spy = ReceiveSpy(production.client.app)
    client = TestClient(spy)
    student = production.bearer(uuid.uuid4(), Role.student)
    platform_admin = production.bearer(admin)
    for method, url in _writes(uuid.uuid4()):
        for headers, status in (({}, 401), (student, 403), (platform_admin, 409)):
            response = client.request(method, url, content=b"x" * 100_000, headers=headers)
            assert response.status_code == status, (method, url, response.text)
            assert spy.read == 0, (method, url, status)


def test_the_spy_sees_an_allowed_write_read_its_body(staging: Http, admin: uuid.UUID) -> None:
    spy = ReceiveSpy(staging.client.app)
    response = TestClient(spy).post(
        f"{PREFIX}/corpus_files/uploads", json=_create_body(), headers=staging.bearer(admin)
    )
    assert response.status_code == 201, response.text
    assert spy.read > 0


def test_upload_put_finalize_over_http(
    staging: Http,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    headers = staging.bearer(admin)
    created = staging.client.post(
        f"{PREFIX}/corpus_files/uploads", json=_create_body(), headers=headers
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert set(body) == {"status", "uploadId", "uploadUrl", "expiresAt"}
    upload_id = body["uploadId"]
    put = staging.client.put(
        f"{PREFIX}/corpus_files/uploads/{upload_id}/content", content=GOOD, headers=headers
    )
    assert put.status_code == 204, put.text
    done = staging.client.post(
        f"{PREFIX}/corpus_files/uploads/{upload_id}/finalize",
        json={"kind": "question_paper", "paper": None, "sourceUrl": None},
        headers=headers,
    )
    assert done.status_code == 201, done.text
    assert done.json()["uploadId"] == upload_id
    assert "no-store" in done.headers["cache-control"]
    assert store.corpus(GOOD_SHA) == GOOD


def test_local_upload_url_is_the_put_route_for_the_upload_id(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    tmp_path: Path,
    in_process_sandbox: None,  # noqa: F811
    admin: uuid.UUID,
) -> None:
    """The client contract: on the local backend, ``uploadUrl`` is exactly the PUT route."""
    local = LocalCorpusStore(tmp_path, corpus_bucket="c", uploads_bucket="u")
    monkeypatch.setitem(REGISTRY, "corpus_files", CorpusFilesDataset(store=lambda: local))
    clients = _http(monkeypatch, sm, local, environment="staging")  # type: ignore[arg-type]
    with closing(clients):
        http = next(clients)
        headers = http.bearer(admin)
        created = http.client.post(
            f"{PREFIX}/corpus_files/uploads", json=_create_body(), headers=headers
        )
        assert created.status_code == 201, created.text
        upload_id = created.json()["uploadId"]
        assert created.json()["uploadUrl"] == f"{PREFIX}/corpus_files/uploads/{upload_id}/content"
        put = http.client.put(created.json()["uploadUrl"], content=GOOD, headers=headers)
        assert put.status_code == 204, put.text
        done = http.client.post(
            f"{PREFIX}/corpus_files/uploads/{upload_id}/finalize",
            json={"kind": "other"},
            headers=headers,
        )
        assert done.status_code == 201, done.text
    assert local.stat(f"sha256/{GOOD_SHA[:2]}/{GOOD_SHA}", area="corpus") is not None


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/corpus_files/uploads", {**_create_body(), "extra": 1}),
        ("/corpus_files/uploads", {"sha256": GOOD_SHA}),
        ("/corpus_files/uploads", [1]),
        ("/corpus_files/uploads", {**_create_body(), "bytes": "12"}),
        ("/corpus_files/uploads/{id}/finalize", {"kind": "other", "extra": 1}),
        ("/corpus_files/uploads/{id}/finalize", {"kind": 3}),
    ],
)
def test_unknown_or_mistyped_fields_are_422(
    staging: Http,
    store: HookStore,
    admin: uuid.UUID,
    path: str,
    body: object,
) -> None:
    url = PREFIX + path.replace("{id}", str(uuid.uuid4()))
    response = staging.client.post(url, json=body, headers=staging.bearer(admin))
    assert response.status_code == 422, response.text
    assert response.json()["detail"]["code"] == "invalid"
    assert store.sessions == []


def test_a_malformed_upload_id_is_invalid_and_no_store(
    staging: Http,
    admin: uuid.UUID,
) -> None:
    response = staging.client.post(
        f"{PREFIX}/corpus_files/uploads/not-a-uuid/finalize",
        json={"kind": "other"},
        headers=staging.bearer(admin),
    )
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid"
    assert "not-a-uuid" not in response.text
    assert "no-store" in response.headers["cache-control"]


def test_put_is_bounded_by_the_declared_size(
    staging: Http,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    headers = staging.bearer(admin)
    upload_id = staging.client.post(
        f"{PREFIX}/corpus_files/uploads", json=_create_body(), headers=headers
    ).json()["uploadId"]
    url = f"{PREFIX}/corpus_files/uploads/{upload_id}/content"

    def chunks() -> Iterator[bytes]:
        yield GOOD
        yield b"more"

    response = staging.client.put(url, content=chunks(), headers=headers)
    assert response.status_code == 413
    assert store.upload(upload_id) is None
    other = make_admin(sm, "other@example.com")
    stranger = staging.client.put(url, content=GOOD, headers=staging.bearer(other))
    assert stranger.status_code == 404
    assert store.upload(upload_id) is None
    assert staging.client.put(url, content=GOOD, headers=headers).status_code == 204
    assert staging.client.put(url, content=GOOD, headers=headers).status_code == 409


def test_a_short_put_stores_nothing_and_can_be_sent_again(
    staging: Http,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    headers = staging.bearer(admin)
    upload_id = staging.client.post(
        f"{PREFIX}/corpus_files/uploads", json=_create_body(), headers=headers
    ).json()["uploadId"]
    url = f"{PREFIX}/corpus_files/uploads/{upload_id}/content"

    short = staging.client.put(url, content=GOOD[:-1], headers=headers)
    assert short.status_code == 409
    assert short.json()["detail"]["code"] == "upload_incomplete"
    assert store.upload(upload_id) is None
    assert staging.client.put(url, content=GOOD, headers=headers).status_code == 204


def test_put_is_404_on_gcs(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    http = next(_http(monkeypatch, sm, store, environment="staging", backend="gcs"))
    upload_id = start(sm, store, admin, write=False)
    response = http.client.put(
        f"{PREFIX}/corpus_files/uploads/{upload_id}/content",
        content=GOOD,
        headers=http.bearer(admin),
    )
    assert response.status_code == 404
    assert store.upload(str(upload_id)) is None


def test_upload_url_is_not_logged_or_audited(
    staging: Http,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
    caplog: pytest.LogCaptureFixture,
) -> None:
    headers = staging.bearer(admin)
    caplog.set_level("DEBUG")
    with structlog.testing.capture_logs() as logs:
        created = staging.client.post(
            f"{PREFIX}/corpus_files/uploads", json=_create_body(), headers=headers
        ).json()
        upload_id = created["uploadId"]
        store.write_upload(upload_id, io.BytesIO(GOOD), max_bytes=len(GOOD))

        def down(*_: object) -> None:
            raise ExternalServiceError(f"failed {created['uploadUrl']} sha256/{GOOD_SHA[:2]}")

        store.hooks["before_promote"] = down
        failed = staging.client.post(
            f"{PREFIX}/corpus_files/uploads/{upload_id}/finalize",
            json={"kind": "other"},
            headers=headers,
        )
        store.hooks.clear()
        done = staging.client.post(
            f"{PREFIX}/corpus_files/uploads/{upload_id}/finalize",
            json={"kind": "other"},
            headers=headers,
        )
    assert failed.status_code == 503
    assert done.status_code == 201
    secret = created["uploadUrl"]
    with sm() as s:
        audit_text = json.dumps(audit_rows(s), default=str)
    seen = json.dumps(logs, default=str) + caplog.text + audit_text + failed.text + done.text
    assert secret not in seen
    assert object_path(GOOD_SHA) not in seen
    assert "sha256/" not in json.dumps(logs, default=str) + caplog.text + failed.text


# -- fix round: fences, unexpected errors, pinned generations ----------------------


def _take_over(sm: sessionmaker[Session], upload_id: uuid.UUID) -> None:  # noqa: F811
    set_row(sm, upload_id, "lease_until = now() + interval '10 minutes'")


def test_a_stale_holder_cannot_reject(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin, write=False)
    other = SAME_SIZE_OTHER
    store.write_upload(str(upload_id), io.BytesIO(other), max_bytes=len(other))
    store.hooks["before_download_to"] = lambda *_: _take_over(sm, upload_id)
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (409, "busy_retry")
    stored = row(sm, upload_id)
    assert (stored["status"], stored["error"]) == ("verifying", None)
    assert stored["lease_until"] is not None
    assert store.upload(str(upload_id)) == other  # the new holder decides, not this one
    assert not any(call[0] == "discard" for call in store.calls)


def test_a_stale_holder_cannot_release(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)

    def taken_over_then_down(*_: object) -> None:
        _take_over(sm, upload_id)
        raise ExternalServiceError("unreachable")

    store.hooks["before_download_to"] = taken_over_then_down
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (503, "busy_retry")
    stored = row(sm, upload_id)
    assert stored["status"] == "verifying"
    assert stored["lease_until"] is not None  # the new holder's lease, untouched


@pytest.mark.parametrize("where", ["save_draft", "store"])
def test_an_unexpected_error_is_retryable_and_not_logged(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
    where: str,
) -> None:
    upload_id = start(sm, store, admin)
    if where == "save_draft":

        def broken(*_: object, **__: object) -> object:
            raise sa.exc.IntegrityError("INSERT secret-bucket", {}, Exception("secret-bucket"))

        monkeypatch.setattr(uploads, "save_draft", broken)
    else:

        def broken_hook(*_: object) -> None:
            raise RuntimeError("secret-bucket")

        store.hooks["before_stat"] = broken_hook
    with structlog.testing.capture_logs() as logs:
        error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (503, "busy_retry")
    stored = row(sm, upload_id)
    assert (stored["status"], stored["lease_until"], stored["error"]) == ("open", None, None)
    assert drafts(sm) == []
    assert "secret-bucket" not in json.dumps(logs, default=str) + json.dumps(error.detail)
    assert any(entry.get("error_type") for entry in logs)
    monkeypatch.undo()
    store.hooks.clear()
    monkeypatch.setitem(REGISTRY, "corpus_files", CorpusFilesDataset(store=lambda: store))
    assert finalize(sm, store, admin, upload_id)["uploadId"] == str(upload_id)


def test_a_bigger_existing_object_is_never_read(
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    store._put("corpus", object_path(GOOD_SHA), GOOD + b"\n" * (1024 * 1024))
    upload_id = start(sm, store, admin)
    assert refused(lambda: finalize(sm, store, admin, upload_id)).code == "object_conflict"
    assert ("download_to", "corpus", object_path(GOOD_SHA)) not in store.calls


def test_object_replaced_during_the_check_is_never_promoted(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    real = uploads.verify_file
    evil = SAME_SIZE_OTHER

    def replaced(path: Path, *, content_type: str, timeout: float) -> object:
        store.replace_upload(str(upload_id), evil)
        return real(path, content_type=content_type, timeout=timeout)

    monkeypatch.setattr(uploads, "verify_file", replaced)
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (503, "busy_retry")
    assert store.corpus(GOOD_SHA) is None
    assert row(sm, upload_id)["status"] == "open"


def test_a_refused_draft_leaves_no_half_written_draft(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    real = uploads.save_draft

    def written_then_refused(*args: Any, **kwargs: Any) -> object:
        real(*args, **kwargs)
        raise AdminError("draft_changed", 409)

    monkeypatch.setattr(uploads, "save_draft", written_then_refused)
    assert refused(lambda: finalize(sm, store, admin, upload_id)).code == "draft_changed"
    assert row(sm, upload_id)["status"] == "verified"
    assert drafts(sm) == []
    with sm() as s:
        actions = [a["action"] for a in audit_rows(s)]
    assert "reference.draft" not in actions
    assert "reference.corpus_upload" in actions


def test_promote_gets_what_is_left_of_the_budget(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    upload_id = start(sm, store, admin)
    monkeypatch.setattr(uploads, "FINALIZE_BUDGET_SECONDS", 30.0)
    finalize(sm, store, admin, upload_id)
    assert 0 < store.promote_timeouts[0] <= 30.0


@pytest.mark.parametrize("state", ["status = 'verifying'", "status = 'rejected'", "expired"])
def test_put_needs_an_open_unexpired_attempt(
    staging: Http,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
    state: str,
) -> None:
    upload_id = start(sm, store, admin, write=False)
    sql = "expires_at = now() - interval '1 second'" if state == "expired" else state
    set_row(sm, upload_id, sql)
    response = staging.client.put(
        f"{PREFIX}/corpus_files/uploads/{upload_id}/content",
        content=GOOD,
        headers=staging.bearer(admin),
    )
    assert (response.status_code, response.json()) == (404, {"detail": {"code": "not_found"}})
    assert store.upload(str(upload_id)) is None


def test_a_json_body_over_16_kib_is_too_large(
    staging: Http,
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    body = json.dumps({**_create_body(), "pad": " " * 0}).replace(",", "," + " " * 17_000, 1)
    response = staging.client.post(
        f"{PREFIX}/corpus_files/uploads",
        content=body,
        headers={**staging.bearer(admin), "Content-Type": "application/json"},
    )
    assert response.status_code == 413
    assert store.sessions == []


def test_a_link_for_a_non_sha_never_reaches_the_database(
    production: Http,
    admin: uuid.UUID,
) -> None:
    app = production.client.app

    def no_database() -> object:
        raise AssertionError("the database was asked")

    app.dependency_overrides[admin_corpus.corpus_sessions] = lambda: no_database  # type: ignore[attr-defined]
    headers = production.bearer(admin)
    for sha in ("not-a-sha", GOOD_SHA.upper(), GOOD_SHA[:-1]):
        response = production.client.get(f"{PREFIX}/corpus_files/{sha}/link", headers=headers)
        assert (response.status_code, response.json()) == (404, {"detail": {"code": "not_found"}})


def test_body_issues_have_the_shape_the_router_gives() -> None:
    from lemely.web.reference_route import validation_issues

    errors = [
        {"loc": ("kind",), "msg": "Input should be 'other'", "type": "literal_error"},
        {"loc": ("paper", "sessionYear"), "msg": "too big", "type": "less_than_equal"},
        {"loc": (), "msg": "Value error", "type": "value_error"},
        {"loc": ("body", "x"), "msg": "Input 'zz' bad", "type": "uuid_parsing"},
    ]
    assert uploads.body_issues(errors) == validation_issues(errors)


def test_no_promote_starts_once_the_budget_is_spent(
    monkeypatch: pytest.MonkeyPatch,
    sm: sessionmaker[Session],  # noqa: F811
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    """Time runs out during the check: the promote is never started, not started and abandoned."""
    upload_id = start(sm, store, admin)
    real_verify = uploads.verify_file
    real_monotonic = time.monotonic

    def slow_verify(*args: Any, **kwargs: Any) -> Any:
        facts = real_verify(*args, **kwargs)
        later = type("Clock", (), {"monotonic": staticmethod(lambda: real_monotonic() + 1000)})
        monkeypatch.setattr(uploads, "time", later)
        return facts

    monkeypatch.setattr(uploads, "verify_file", slow_verify)
    error = refused(lambda: finalize(sm, store, admin, upload_id))
    assert (error.status, error.code) == (503, "busy_retry")
    time.sleep(0.3)  # an abandoned step would have run by now
    assert not any(call[0] == "promote" for call in store.calls)
    assert row(sm, upload_id)["status"] == "open"


def test_http_create_refuses_a_zip_with_its_reason(
    staging: Http,
    store: HookStore,
    admin: uuid.UUID,
) -> None:
    body = {**_create_body(_a_zip()), "contentType": "application/zip"}
    answer = staging.client.post(
        f"{PREFIX}/corpus_files/uploads", json=body, headers=staging.bearer(admin)
    )
    assert answer.status_code == 422
    assert answer.json()["detail"]["reason"] == "zip_not_accepted"
    assert "no-store" in answer.headers["cache-control"]
    assert store.sessions == []
