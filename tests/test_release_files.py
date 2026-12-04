"""Staging corpus files in production and promoting them at commit (Task 6, Review Focus 3).

Production fetches each file through the real download guard over an ``httpx.MockTransport``
(never the network), keeps it in the uploads bucket under a fresh path, re-reads exactly the
generation it wrote and checks it in the sandbox. Only ``promote_files`` touches the corpus
bucket, create-only and pinned to the verified generation.
"""

from __future__ import annotations

import functools
import hashlib
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, BinaryIO

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker

from lemely.io import corpus_copy
from lemely.io.storage import ObjectStat
from lemely.reference_admin import release_files, uploads
from lemely.reference_admin.canonical import canonical_json, content_sha256
from lemely.reference_admin.datasets.corpus_files import object_path
from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.gate import PRODUCTION_SERVICE
from lemely.reference_admin.release_bundle import manifest_sha256
from lemely.reference_admin.release_transfer import (
    TransferView,
    abandon,
    get_transfer,
    open_transfer,
    store_chunk,
)
from lemely.runtime.config import Settings
from lemely.runtime.errors import ExternalServiceError
from lemely.runtime.sandbox import SandboxFailure, SandboxTimeout
from tests.reference_admin_db import engine, make_admin, sm  # noqa: F401
from tests.sandbox_fixtures import in_process_sandbox  # noqa: F401
from tests.storage_fakes import FakeCorpusStore
from tests.test_web_admin_corpus import HookStore, pdf_bytes

SOURCE = "fake-corpus-staging"
PRODUCTION = Settings.model_validate(
    {
        "environment": "production",
        "supabase": {"jwt_secret": "a" * 48},
        "storage": {"release_source_bucket": SOURCE},
    }
)
STAGING = Settings.model_validate({"environment": "staging", "supabase": {"jwt_secret": "a" * 48}})
PDF = "application/pdf"
ONE = pdf_bytes(1, "one")
TWO = pdf_bytes(1, "two")


@pytest.fixture(autouse=True)
def _production_service(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K_SERVICE", PRODUCTION_SERVICE)


class Staging:
    """Staging's corpus bucket behind a mock transport, and every request production made."""

    def __init__(self) -> None:
        self.store = FakeCorpusStore(corpus_bucket=SOURCE)
        self.files: dict[str, bytes] = {}
        self.requests: list[httpx.Request] = []
        self.fail: list[Callable[[httpx.Request], httpx.Response]] = []
        self.during: Callable[[], None] | None = None

    def add(self, data: bytes) -> str:
        sha = hashlib.sha256(data).hexdigest()
        self.files[sha] = data
        return sha

    def link(self, sha: str) -> str:
        return self.store.signed_copy(object_path(sha))

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.during is not None:
            self.during()
        if self.fail:
            return self.fail.pop(0)(request)
        sha = request.url.path.rsplit("/", 1)[-1]
        data = self.files[sha]
        return httpx.Response(200, stream=_Body(data), headers={"Content-Length": str(len(data))})


class _Body(httpx.SyncByteStream):
    """A body that streams, as a real one does (``content=`` would be read up front)."""

    def __init__(self, data: bytes) -> None:
        self._data = data

    def __iter__(self) -> Iterator[bytes]:
        yield self._data


class Production(HookStore):
    """Production's two buckets; ``after_put_new`` runs once the upload object is written."""

    def put_new(self, path: str, source: BinaryIO, *, size: int, content_type: str) -> ObjectStat:
        self.calls.append(("put_new", "uploads", path))
        stat = super().put_new(path, source, size=size, content_type=content_type)
        self._hook("after_put_new", path, stat)
        return stat

    def area(self, area: str) -> dict[str, bytes]:
        return {k: v for (a, k), (_, v) in self.objects.items() if a == area}


@pytest.fixture
def staging(monkeypatch: pytest.MonkeyPatch) -> Staging:
    source = Staging()
    transport = httpx.MockTransport(source.handle)
    monkeypatch.setattr(
        release_files,
        "download_copy",
        functools.partial(corpus_copy.download_copy, _transport=transport),
    )
    return source


@pytest.fixture
def store(in_process_sandbox: None) -> Production:  # noqa: F811
    return Production()


@pytest.fixture
def admin(sm: sessionmaker[Session]) -> uuid.UUID:  # noqa: F811
    return make_admin(sm, "admin@example.com")


# ---------------------------------------------------------------------------
# Helpers.
# ---------------------------------------------------------------------------


def _row(data: bytes, **over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "sha256": hashlib.sha256(data).hexdigest(),
        "kind": "question_paper",
        "paper": None,
        "sourceUrl": None,
        "filename": "0625_s23_qp_11.pdf",
        "contentType": PDF,
        "bytes": len(data),
        "pages": 1,
    }
    row.update(over)
    return row


def _transfer(
    sm: sessionmaker[Session],  # noqa: F811
    admin_id: uuid.UUID,
    *rows: dict[str, Any],
    complete: bool = True,
) -> TransferView:
    """An incoming transfer of one ``corpus_files`` chunk holding ``rows``."""
    body = canonical_json({"dataset": "corpus_files", "seq": 0, "rows": list(rows)})
    rows_sha = hashlib.sha256("".join(content_sha256(r) for r in rows).encode()).hexdigest()
    manifest: dict[str, Any] = {
        "format": 1,
        "environment": "staging",
        "bundleId": str(uuid.uuid4()),
        "createdAt": "2026-12-01T00:00:00+00:00",
        "schemaRevision": "0065_reference_release",
        "referenceVersion": 3,
        "datasets": {
            "corpus_files": {
                "schemaVersion": 1,
                "count": len(rows),
                "rowsSha256": rows_sha,
                "chunks": [
                    {"seq": 0, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
                ],
                "excluded": {"locked": 0, "protected": 0, "pendingDrafts": 0},
            }
        },
    }
    view = open_transfer(
        sm,
        manifest=manifest,
        manifest_sha256=manifest_sha256(manifest),
        admin_id=admin_id,
        settings=PRODUCTION,
    )
    if complete:
        store_chunk(
            sm,
            transfer_id=view.id,
            dataset="corpus_files",
            seq=0,
            sha256=hashlib.sha256(body).hexdigest(),
            body=body,
            admin_id=admin_id,
            settings=PRODUCTION,
        )
    return view


def _stage(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    view: TransferView,
    admin_id: uuid.UUID,
    sha: str,
    url: str,
    settings: Settings = PRODUCTION,
) -> str:
    return release_files.stage_file(
        sm,
        store,
        transfer_id=view.id,
        sha256=sha,
        url=url,
        admin_id=admin_id,
        settings=settings,
    )


def _promote(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    view: TransferView,
    seconds: float = 60.0,
) -> int:
    return release_files.promote_files(
        sm, store, transfer_id=view.id, deadline=time.monotonic() + seconds
    )


def _refused(code: str, status: int, call: Callable[[], object]) -> AdminError:
    with pytest.raises(AdminError) as caught:
        call()
    assert (caught.value.code, caught.value.status) == (code, status), caught.value.detail
    return caught.value


def _files(sm: sessionmaker[Session], view: TransferView) -> dict[str, dict[str, Any]]:  # noqa: F811
    with sm() as s:
        return {
            r["sha256"]: dict(r)
            for r in s.execute(
                sa.text(
                    "SELECT f.sha256, f.status, f.error, f.upload_id, u.status AS upload_status,"
                    " u.object_path, u.generation, u.facts, u.lease_until"
                    " FROM release_files f LEFT JOIN corpus_uploads u ON u.id = f.upload_id"
                    " WHERE f.transfer_id = :t"
                ),
                {"t": view.id},
            ).mappings()
        }


def _uploads(sm: sessionmaker[Session]) -> list[dict[str, Any]]:  # noqa: F811
    with sm() as s:
        return [dict(r) for r in s.execute(sa.text("SELECT * FROM corpus_uploads")).mappings()]


def _verified_and_promoted(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin_id: uuid.UUID,
    data: bytes,
) -> None:
    """``data`` released once already: a verified upload and its canonical object."""
    sha = staging.add(data)
    view = _transfer(sm, admin_id, _row(data))
    assert _stage(sm, store, view, admin_id, sha, staging.link(sha)) == "staged"
    assert _promote(sm, store, view) == 0


# ---------------------------------------------------------------------------
# Staging a file.
# ---------------------------------------------------------------------------


def test_stage_then_promote_round_trip(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))

    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"

    [request] = staging.requests
    assert request.url.host == "storage.googleapis.com"
    assert request.url.path == f"/{SOURCE}/{object_path(sha)}"
    files = _files(sm, view)
    assert files[sha]["status"] == "staged"
    assert files[sha]["error"] is None
    assert files[sha]["upload_status"] == "verified"
    assert files[sha]["facts"] == {"pages": 1}
    assert files[sha]["lease_until"] is None
    assert store.area("uploads") == {files[sha]["object_path"]: ONE}
    assert store.area("corpus") == {}
    assert store.stat(files[sha]["object_path"]).generation == files[sha]["generation"]  # type: ignore[union-attr]
    with sm() as s:
        shown = get_transfer(s, transfer_id=view.id, admin_id=admin, settings=PRODUCTION).files
    assert [(f.sha256, f.bytes, f.status, f.error) for f in shown] == [
        (sha, len(ONE), "staged", None)
    ]

    assert _promote(sm, store, view) == 0

    assert store.area("corpus") == {object_path(sha): ONE}
    assert store.area("uploads") == {}  # the quarantine copy is discarded once promoted
    assert _files(sm, view)[sha]["status"] == "promoted"
    # Asked again, the file is present: no connection is made.
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "present"
    assert len(staging.requests) == 1


def _listed(view: TransferView) -> list[tuple[str, int | None, str]]:
    return [(f.sha256, f.bytes, f.status) for f in view.files]


def test_the_transfer_lists_its_files_once_every_chunk_is_in(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    admin: uuid.UUID,
) -> None:
    # The client copies exactly the files the transfer lists, before any file call.
    sha = hashlib.sha256(ONE).hexdigest()
    waiting = _transfer(sm, admin, _row(ONE), complete=False)
    planned = release_files.plan_files(
        sm, store, transfer_id=waiting.id, admin_id=admin, settings=PRODUCTION
    )
    assert (planned.missing_chunks != [], planned.files) == (True, [])

    view = _transfer(sm, admin, _row(ONE))
    planned = release_files.plan_files(
        sm, store, transfer_id=view.id, admin_id=admin, settings=PRODUCTION
    )
    assert _listed(planned) == [(sha, len(ONE), "needed")]
    again = release_files.plan_files(
        sm, store, transfer_id=view.id, admin_id=admin, settings=PRODUCTION
    )
    assert _listed(again) == _listed(planned)


def _planned_at(sm: sessionmaker[Session], view: TransferView) -> object:  # noqa: F811
    with sm() as s:
        return s.scalar(
            sa.text("SELECT files_planned_at FROM release_transfers WHERE id = :t"), {"t": view.id}
        )


def _counting_reads(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    reads: list[uuid.UUID] = []
    real = release_files.load_rows

    def counted(session: Session, transfer_id: uuid.UUID, **kw: Any) -> Any:
        reads.append(transfer_id)
        return real(session, transfer_id, **kw)

    monkeypatch.setattr(release_files, "load_rows", counted)
    return reads


def test_an_all_unchanged_bundle_is_read_once(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every file is already production's: the plan lists them promoted, nothing to copy.
    _verified_and_promoted(sm, store, staging, admin, ONE)
    view = _transfer(sm, admin, _row(ONE))
    reads = _counting_reads(monkeypatch)

    def plan() -> TransferView:
        return release_files.plan_files(
            sm, store, transfer_id=view.id, admin_id=admin, settings=PRODUCTION
        )

    assert [f.status for f in plan().files] == ["promoted"]
    assert (reads, _planned_at(sm, view) is not None) == ([view.id], True)
    assert [f.status for f in plan().files] == ["promoted"]
    assert reads == [view.id]


def test_staging_and_promoting_do_not_read_a_planned_bundle_again(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = _transfer(sm, admin, _row(ONE))
    sha = staging.add(ONE)
    reads = _counting_reads(monkeypatch)
    release_files.plan_files(sm, store, transfer_id=view.id, admin_id=admin, settings=PRODUCTION)
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"
    assert _promote(sm, store, view) == 0
    assert _promote(sm, store, view) == 0
    assert reads == [view.id]


def test_a_bundle_without_files_is_planned_once_without_reading_it(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_reference_datasets import component
    from tests.test_release_commit import _transfer as _tables_transfer

    transfer_id = _tables_transfer(sm, admin, {"grade_boundaries": [component()]})
    reads = _counting_reads(monkeypatch)
    views = [
        release_files.plan_files(
            sm, store, transfer_id=transfer_id, admin_id=admin, settings=PRODUCTION
        )
        for _ in range(2)
    ]
    assert [v.files for v in views] == [[], []]
    assert reads == []
    assert _planned_at(sm, views[0]) is not None


def test_two_concurrent_gets_make_one_plan(
    sm: sessionmaker[Session],  # noqa: F811
    engine: sa.Engine,  # noqa: F811
    store: Production,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = _transfer(sm, admin, _row(ONE), _row(TWO))
    both = threading.Barrier(2, timeout=30)
    real = release_files.needed_files

    def together(*a: Any, **kw: Any) -> Any:
        found = real(*a, **kw)
        both.wait()  # both planners have read the bundle before either writes
        return found

    monkeypatch.setattr(release_files, "needed_files", together)
    writes: list[str] = []

    def spy(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        if statement.lstrip().upper().startswith("INSERT INTO RELEASE_FILES"):
            writes.append(statement)

    event.listen(engine, "before_cursor_execute", spy)
    out: list[TransferView | BaseException] = []

    def get() -> None:
        try:
            out.append(
                release_files.plan_files(
                    sm, store, transfer_id=view.id, admin_id=admin, settings=PRODUCTION
                )
            )
        except BaseException as exc:
            out.append(exc)

    threads = [threading.Thread(target=get) for _ in range(2)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
    finally:
        event.remove(engine, "before_cursor_execute", spy)
    assert [type(o) for o in out] == [TransferView, TransferView], out
    assert len(writes) == 1
    assert sorted(_files(sm, view)) == sorted(hashlib.sha256(d).hexdigest() for d in (ONE, TWO))


def test_planning_files_checks_the_caller_and_the_gate_first(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    view = _transfer(sm, admin, _row(ONE))
    other = make_admin(sm, "other@example.com")
    _refused(
        "not_found",
        404,
        lambda: release_files.plan_files(
            sm, store, transfer_id=view.id, admin_id=other, settings=PRODUCTION
        ),
    )
    monkeypatch.delenv("K_SERVICE")
    _refused(
        "release_in_production",
        409,
        lambda: release_files.plan_files(
            sm, store, transfer_id=view.id, admin_id=admin, settings=PRODUCTION
        ),
    )
    assert _files(sm, view) == {}


def test_a_closed_transfer_plans_nothing(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    admin: uuid.UUID,
) -> None:
    view = _transfer(sm, admin, _row(ONE))
    with sm.begin() as s:
        s.execute(
            sa.text(
                "UPDATE release_transfers SET expires_at = now() - interval '1 second'"
                " WHERE id = :t"
            ),
            {"t": view.id},
        )
    planned = release_files.plan_files(
        sm, store, transfer_id=view.id, admin_id=admin, settings=PRODUCTION
    )
    assert planned.files == []
    assert _files(sm, view) == {}

    abandoned = _transfer(sm, admin, _row(TWO))
    abandon(sm, transfer_id=abandoned.id, admin_id=admin, settings=PRODUCTION)
    planned = release_files.plan_files(
        sm, store, transfer_id=abandoned.id, admin_id=admin, settings=PRODUCTION
    )
    assert (planned.status, planned.files) == ("abandoned", [])


def test_staging_twice_does_not_download_again(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"
    assert len(staging.requests) == 1


def test_a_file_already_in_production_is_present_without_a_link(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    _verified_and_promoted(sm, store, staging, admin, ONE)
    sha = hashlib.sha256(ONE).hexdigest()
    before = len(staging.requests)

    view = _transfer(sm, admin, _row(ONE, filename="again.pdf"))

    assert _stage(sm, store, view, admin, sha, "https://example.com/not-a-link") == "present"
    assert len(staging.requests) == before
    assert _files(sm, view)[sha]["status"] == "promoted"
    assert _promote(sm, store, view) == 0


def test_a_file_released_since_the_plan_is_present(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha, other = staging.add(ONE), staging.add(TWO)
    view = _transfer(sm, admin, _row(ONE), _row(TWO))
    assert _stage(sm, store, view, admin, other, staging.link(other)) == "staged"  # planned
    assert _files(sm, view)[sha]["status"] == "needed"
    _verified_and_promoted(sm, store, staging, admin, ONE)  # another release brings it in
    before = len(staging.requests)

    assert _stage(sm, store, view, admin, sha, "https://example.com/not-a-link") == "present"

    assert len(staging.requests) == before
    assert _files(sm, view)[sha]["status"] == "promoted"


def test_an_expired_attempt_with_a_canonical_object_is_not_present(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    first = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, first, admin, sha, staging.link(sha)) == "staged"
    del store.objects[("uploads", _files(sm, first)[sha]["object_path"])]
    _refused("files_unstaged", 409, lambda: _promote(sm, store, first))  # attempt now expired
    store._put("corpus", object_path(sha), ONE)
    second = _transfer(sm, admin, _row(ONE, filename="b.pdf"))
    assert _stage(sm, store, second, admin, sha, staging.link(sha)) == "staged"
    assert len(staging.requests) == 2


def test_promote_needs_no_staging_for_files_already_held(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    _verified_and_promoted(sm, store, staging, admin, ONE)
    view = _transfer(sm, admin, _row(ONE, filename="again.pdf"))
    assert _promote(sm, store, view) == 0
    assert _files(sm, view)[hashlib.sha256(ONE).hexdigest()]["status"] == "promoted"


def test_a_verified_upload_without_its_canonical_object_is_not_present(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    first = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, first, admin, sha, staging.link(sha)) == "staged"  # verified, held
    second = _transfer(sm, admin, _row(ONE, filename="b.pdf"))
    assert _files(sm, second) == {}
    assert _stage(sm, store, second, admin, sha, staging.link(sha)) == "staged"
    assert len(staging.requests) == 2


def test_a_canonical_object_without_a_verified_upload_is_not_present(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    store._put("corpus", object_path(sha), ONE)
    view = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"
    assert len(staging.requests) == 1


def test_hash_is_rechecked_by_production(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    staging.files[sha] = ONE[:-1] + bytes([ONE[-1] ^ 1])  # same length, other bytes
    view = _transfer(sm, admin, _row(ONE))

    error = _refused(
        "file_rejected", 422, lambda: _stage(sm, store, view, admin, sha, staging.link(sha))
    )

    assert error.detail["reason"] == "hash mismatch"
    assert _files(sm, view)[sha]["status"] == "needed"
    assert _files(sm, view)[sha]["error"] == "hash mismatch"
    assert store.objects == {}


def test_hash_is_rechecked_from_the_stored_generation(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))

    def tamper(path: str, stat: ObjectStat) -> None:  # the same generation, other bytes
        store.objects[("uploads", path)] = (stat.generation, ONE[:-1] + b"\x00")

    store.hooks["after_put_new"] = tamper
    error = _refused(
        "file_rejected", 422, lambda: _stage(sm, store, view, admin, sha, staging.link(sha))
    )

    assert error.detail["reason"] == "hash_mismatch"
    files = _files(sm, view)
    assert (files[sha]["status"], files[sha]["upload_status"]) == ("needed", "rejected")
    assert store.objects == {}  # the refused generation is discarded


def test_verify_reads_only_the_generation_it_wrote(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    store.hooks["after_put_new"] = lambda path, _stat: store.replace_upload(path, ONE)

    _refused("copy_failed", 503, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))

    files = _files(sm, view)
    assert (files[sha]["status"], files[sha]["upload_status"]) == ("needed", "open")


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"pages": 2}, "facts_mismatch"),
        ({"pages": None}, "facts_mismatch"),
        ({"contentType": "image/png"}, "type_mismatch"),
    ],
)
def test_facts_that_differ_from_the_row_are_rejected(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    over: dict[str, Any],
    reason: str,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE, **over))

    error = _refused(
        "file_rejected", 422, lambda: _stage(sm, store, view, admin, sha, staging.link(sha))
    )

    assert error.detail["reason"] == reason
    files = _files(sm, view)
    assert (files[sha]["status"], files[sha]["error"]) == ("needed", reason)
    assert files[sha]["upload_status"] == "rejected"
    assert store.objects == {}
    # The release cannot commit: nothing is promoted while a file is still needed.
    error = _refused("files_unstaged", 409, lambda: _promote(sm, store, view))
    assert error.detail["files"] == [sha]


def test_a_present_file_whose_row_disagrees_is_not_present(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    _verified_and_promoted(sm, store, staging, admin, ONE)
    sha = hashlib.sha256(ONE).hexdigest()
    view = _transfer(sm, admin, _row(ONE, pages=3))

    error = _refused(
        "file_rejected", 422, lambda: _stage(sm, store, view, admin, sha, staging.link(sha))
    )
    assert error.detail["reason"] == "facts_mismatch"


def test_hash_not_in_the_manifest_is_404(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    staging.add(ONE)
    other = staging.add(TWO)
    view = _transfer(sm, admin, _row(ONE))

    _refused("not_found", 404, lambda: _stage(sm, store, view, admin, other, staging.link(other)))
    _refused("invalid", 422, lambda: _stage(sm, store, view, admin, "A" * 64, staging.link(other)))
    assert staging.requests == []
    assert _uploads(sm) == []


def test_other_admin_and_unknown_transfer_are_404(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    other = make_admin(sm, "other@example.com")

    _refused("not_found", 404, lambda: _stage(sm, store, view, other, sha, staging.link(sha)))
    ghost = TransferView(uuid.uuid4(), "open", [], [], None, None, view.expires_at)
    _refused("not_found", 404, lambda: _stage(sm, store, ghost, admin, sha, staging.link(sha)))
    assert staging.requests == []


def test_an_incomplete_transfer_is_refused(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE), complete=False)
    _refused(
        "transfer_incomplete", 409, lambda: _stage(sm, store, view, admin, sha, staging.link(sha))
    )
    assert staging.requests == []


def _other_bucket(staging: Staging, sha: str) -> str:
    return FakeCorpusStore(corpus_bucket="lemely-corpus-production").signed_copy(object_path(sha))


REFUSED_LINKS: dict[str, Callable[[Staging, str, str], str]] = {
    "other bucket": lambda st, sha, _other: _other_bucket(st, sha),
    "other file's link": lambda st, _sha, other: st.link(other),
    "plain http": lambda st, sha, _o: st.link(sha).replace("https://", "http://"),
    "other host": lambda st, sha, _o: st.link(sha).replace("storage.googleapis.com", "evil.test"),
    "userinfo": lambda st, sha, _o: st.link(sha).replace("https://", "https://u:p@"),
    "metadata server": lambda _st, sha, _o: f"http://169.254.169.254/{SOURCE}/{object_path(sha)}",
}


@pytest.mark.parametrize("case", list(REFUSED_LINKS))
def test_refused_link_makes_no_connection(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    case: str,
) -> None:
    sha = staging.add(ONE)
    other = staging.add(TWO)
    view = _transfer(sm, admin, _row(ONE), _row(TWO))
    url = REFUSED_LINKS[case](staging, sha, other)

    _refused("link_refused", 422, lambda: _stage(sm, store, view, admin, sha, url))

    assert staging.requests == []
    assert _uploads(sm) == []
    assert _files(sm, view)[sha]["status"] == "needed"
    assert store.objects == {}


def test_no_source_bucket_refuses_every_link(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    unset = PRODUCTION.model_copy(
        update={"storage": PRODUCTION.storage.model_copy(update={"release_source_bucket": None})}
    )
    _refused(
        "link_refused", 422, lambda: _stage(sm, store, view, admin, sha, staging.link(sha), unset)
    )
    assert staging.requests == []


def test_staging_refuses_before_any_query(store: Production, staging: Staging) -> None:
    class Exploding:
        def __call__(self) -> Any:
            raise AssertionError("queried")

        begin = __call__

    for settings in (STAGING, PRODUCTION.model_copy(update={"environment": "staging"})):
        _refused(
            "release_in_production",
            409,
            lambda s=settings: release_files.stage_file(
                Exploding(),  # type: ignore[arg-type]
                store,
                transfer_id=uuid.uuid4(),
                sha256="0" * 64,
                url="x",
                admin_id=uuid.uuid4(),
                settings=s,
            ),
        )


@pytest.mark.parametrize(
    "failure",
    [
        lambda r: (_ for _ in ()).throw(httpx.ConnectError("down", request=r)),
        lambda _r: httpx.Response(503),
    ],
    ids=["unreachable", "busy"],
)
def test_retry_after_network_failure_succeeds(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    failure: Callable[[httpx.Request], httpx.Response],
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    staging.fail.append(failure)
    link = staging.link(sha)

    _refused("copy_failed", 503, lambda: _stage(sm, store, view, admin, sha, link))

    files = _files(sm, view)
    assert (files[sha]["status"], files[sha]["error"]) == ("needed", None)
    assert (files[sha]["upload_status"], files[sha]["lease_until"]) == ("open", None)
    first_path = files[sha]["object_path"]
    assert store.objects == {}
    signature = link.rsplit("=", 1)[-1]
    out = capsys.readouterr()
    assert signature not in caplog.text + out.out + out.err

    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"
    files = _files(sm, view)
    assert files[sha]["status"] == "staged"
    assert files[sha]["object_path"] != first_path  # a takeover writes under a fresh path
    assert len(_uploads(sm)) == 1


def test_a_failed_check_discards_what_it_wrote(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))

    def outage(*_args: object) -> None:
        raise ExternalServiceError("storage is down")

    store.hooks["before_download_to"] = outage
    _refused("copy_failed", 503, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))
    assert store.objects == {}
    assert _files(sm, view)[sha]["upload_status"] == "open"


def test_a_record_abandoned_after_its_commit_keeps_the_staged_generation(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The deadline can abandon the record step after its transaction committed: the
    generation the row now names stays, so staging again needs no second download."""
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    real = release_files._record

    def committed_then_abandoned(*args: Any) -> None:
        real(*args)
        raise uploads.StepOverrun

    monkeypatch.setattr(release_files, "_record", committed_then_abandoned)
    _refused("copy_failed", 503, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))
    assert _files(sm, view)[sha]["status"] == "staged"
    assert store.area("uploads") != {}

    monkeypatch.setattr(release_files, "_record", real)
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"
    assert len(staging.requests) == 1


def test_a_live_lease_is_busy(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    staging.fail.append(lambda _r: httpx.Response(503))
    _refused("copy_failed", 503, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))
    with sm.begin() as s:
        s.execute(
            sa.text(
                "UPDATE corpus_uploads SET status = 'verifying',"
                " lease_until = now() + interval '1 minute'"
            )
        )
    _refused("busy_retry", 409, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))
    assert len(staging.requests) == 1
    with sm.begin() as s:  # the holder died: its lease runs out and the next call takes over
        s.execute(sa.text("UPDATE corpus_uploads SET lease_until = now() - interval '1 second'"))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"


def test_a_lost_lease_changes_nothing(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))

    def taken_over() -> None:
        with sm.begin() as s:
            s.execute(
                sa.text("UPDATE corpus_uploads SET lease_until = now() + interval '9 minutes'")
            )

    staging.during = taken_over
    _refused("busy_retry", 409, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))

    files = _files(sm, view)
    assert (files[sha]["status"], files[sha]["upload_status"]) == ("needed", "verifying")


def test_one_copy_at_a_time_shared_with_finalize(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    monkeypatch.setattr(uploads, "PROCESS_LOCK_WAIT_SECONDS", 0.05)
    assert uploads._FINALIZE_LOCK.acquire(timeout=1)
    try:
        _refused("busy_retry", 409, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))
    finally:
        uploads._FINALIZE_LOCK.release()
    assert staging.requests == []
    assert _files(sm, view)[sha]["upload_status"] is None


def test_an_abandoned_step_keeps_the_slot_and_its_scratch_until_it_exits(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At the budget staging answers 503, but the read-back in flight keeps the process
    slot and the file it writes until it returns, as finalize's does."""
    one, two = staging.add(ONE), staging.add(TWO)
    view = _transfer(sm, admin, _row(ONE), _row(TWO))
    monkeypatch.setattr(release_files, "STAGE_BUDGET_SECONDS", 1.0)
    monkeypatch.setattr(release_files, "AFTER_COPY_SECONDS", 0.0)
    monkeypatch.setattr(release_files, "_COPY_EXTRA_SECONDS", 0.0)
    monkeypatch.setattr(uploads, "PROCESS_LOCK_WAIT_SECONDS", 0.05)
    go, done = threading.Event(), threading.Event()
    outcome: list[object] = []
    real = store.download_to

    def held(path: str, dest: BinaryIO, **kwargs: Any) -> str:
        go.wait(10)
        try:  # fails: the abandoned attempt discarded its upload generation meanwhile
            return real(path, dest, **kwargs)
        finally:
            assert Path(dest.name).parent.is_dir()  # still there while the step runs
            outcome.append(Path(dest.name).parent)
            done.set()

    monkeypatch.setattr(store, "download_to", held)
    try:
        _refused("copy_failed", 503, lambda: _stage(sm, store, view, admin, one, staging.link(one)))
        _refused("busy_retry", 409, lambda: _stage(sm, store, view, admin, two, staging.link(two)))
    finally:
        go.set()
        assert done.wait(10)
    [scratch] = outcome
    assert isinstance(scratch, Path)
    for _ in range(500):  # the slot and the scratch go once the step has returned
        if not uploads._FINALIZE_LOCK.locked() and not scratch.exists():
            break
        time.sleep(0.01)
    assert not uploads._FINALIZE_LOCK.locked()
    assert not scratch.exists()
    monkeypatch.setattr(store, "download_to", real)
    monkeypatch.setattr(release_files, "STAGE_BUDGET_SECONDS", 110.0)
    assert _stage(sm, store, view, admin, one, staging.link(one)) == "staged"


def test_the_copy_gets_what_the_request_budget_leaves(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[float] = []
    real = release_files.download_copy

    def spy(*args: Any, **kwargs: Any) -> None:
        seen.append(kwargs["deadline_seconds"])
        real(*args, **kwargs)

    monkeypatch.setattr(release_files, "download_copy", spy)
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"
    [given] = seen
    worst = corpus_copy.COPY_WORST_CASE_SECONDS - corpus_copy.COPY_DEADLINE_SECONDS
    assert 0 < given <= corpus_copy.COPY_DEADLINE_SECONDS
    assert given + worst + release_files.AFTER_COPY_SECONDS <= release_files.STAGE_BUDGET_SECONDS

    # A tighter budget: the copy's connect and header time comes out of its share too.
    tight = worst + release_files.AFTER_COPY_SECONDS + 15
    monkeypatch.setattr(release_files, "STAGE_BUDGET_SECONDS", tight)
    sha3 = staging.add(pdf_bytes(1, "three"))
    view3 = _transfer(sm, admin, _row(staging.files[sha3]))
    assert _stage(sm, store, view3, admin, sha3, staging.link(sha3)) == "staged"
    assert 0 < seen[-1] <= 15

    monkeypatch.setattr(release_files, "STAGE_BUDGET_SECONDS", release_files.AFTER_COPY_SECONDS)
    sha2 = staging.add(TWO)
    view2 = _transfer(sm, admin, _row(TWO))
    _refused("copy_failed", 503, lambda: _stage(sm, store, view2, admin, sha2, staging.link(sha2)))
    assert len(seen) == 2  # no time left for a copy: none is started


def test_staging_writes_nothing_to_the_corpus_bucket(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"
    assert store.area("corpus") == {}
    assert all(op != "promote" for op, _area, _path in store.calls)
    assert all(
        area == "uploads" for op, area, _p in store.calls if op in ("put_new", "download_to")
    )


def test_abandoned_transfer_leaves_only_the_uploads_object(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"

    abandon(sm, transfer_id=view.id, admin_id=admin, settings=PRODUCTION)

    assert store.area("corpus") == {}
    assert list(store.area("uploads").values()) == [ONE]
    _refused("transfer_closed", 409, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))
    _refused("transfer_closed", 409, lambda: _promote(sm, store, view))
    assert store.area("corpus") == {}


def test_an_expired_transfer_stages_nothing(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    with sm.begin() as s:
        s.execute(sa.text("UPDATE release_transfers SET expires_at = now() - interval '1 second'"))
    _refused("bundle_expired", 409, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))
    assert staging.requests == []


# ---------------------------------------------------------------------------
# Promoting at commit.
# ---------------------------------------------------------------------------


def test_promote_reuses_an_existing_equal_object(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    store._put("corpus", object_path(sha), ONE)
    before = store.stat(object_path(sha), area="corpus")
    view = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"

    assert _promote(sm, store, view) == 0

    assert store.stat(object_path(sha), area="corpus") == before
    assert _files(sm, view)[sha]["status"] == "promoted"


@pytest.mark.parametrize("held", [TWO, ONE[:-1] + b"\x00"], ids=["other size", "same size"])
def test_different_existing_object_is_object_conflict_and_commits_nothing(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    held: bytes,
) -> None:
    sha = staging.add(ONE)
    store._put("corpus", object_path(sha), held)
    before = store.stat(object_path(sha), area="corpus")
    view = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"

    _refused("object_conflict", 409, lambda: _promote(sm, store, view))

    assert store.stat(object_path(sha), area="corpus") == before
    assert store.area("corpus") == {object_path(sha): held}
    assert _files(sm, view)[sha]["status"] == "staged"


def test_promote_is_pinned_to_the_verified_generation(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"
    path = _files(sm, view)[sha]["object_path"]
    store.replace_upload(path, TWO)  # other bytes under the same name: a new generation

    _refused("files_unstaged", 409, lambda: _promote(sm, store, view))

    assert store.area("corpus") == {}
    assert _files(sm, view)[sha]["status"] == "needed"


def test_expired_quarantine_object_is_downloaded_again(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"
    first = _files(sm, view)[sha]["object_path"]
    del store.objects[("uploads", first)]  # the uploads bucket's lifecycle rule removed it

    # Commit finds it gone: nothing is promoted and the file is needed again.
    error = _refused("files_unstaged", 409, lambda: _promote(sm, store, view))
    assert error.detail["files"] == [sha]
    files = _files(sm, view)
    assert (files[sha]["status"], files[sha]["error"]) == ("needed", "expired")
    assert files[sha]["upload_status"] == "expired"

    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"
    assert len(staging.requests) == 2
    assert _files(sm, view)[sha]["object_path"] != first
    assert _promote(sm, store, view) == 0
    assert store.area("corpus") == {object_path(sha): ONE}


@pytest.mark.parametrize("how", ["deleted", "replaced"])
def test_staging_again_after_the_quarantine_object_expired_downloads_again(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    how: str,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"
    path = _files(sm, view)[sha]["object_path"]
    if how == "deleted":
        del store.objects[("uploads", path)]
    else:  # same name, a new generation: no longer what was verified
        store.replace_upload(path, ONE)

    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"

    assert len(staging.requests) == 2
    assert [u["status"] for u in _uploads(sm) if u["id"] != _files(sm, view)[sha]["upload_id"]] == [
        "expired"
    ]


def test_promote_stops_at_the_deadline(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    shas = [staging.add(ONE), staging.add(TWO)]
    view = _transfer(sm, admin, _row(ONE), _row(TWO))
    for sha in shas:
        assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"

    assert _promote(sm, store, view, seconds=0) == 2
    assert store.area("corpus") == {}
    assert _promote(sm, store, view) == 0
    assert len(store.area("corpus")) == 2


def test_promote_without_files_promotes_nothing(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    error = _refused("files_unstaged", 409, lambda: _promote(sm, store, view))
    assert error.detail["files"] == [sha]  # never asked for: still needed


# ---------------------------------------------------------------------------
# What a release needs.
# ---------------------------------------------------------------------------


def test_needed_files_lists_every_file_and_what_production_holds(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    _verified_and_promoted(sm, store, staging, admin, ONE)
    with sm() as s:
        needs = release_files.needed_files(
            s, store, {"corpus_files": [_row(TWO, pages=1), _row(ONE)], "exam_dates": []}
        )
    by_sha = {n.sha256: n for n in needs}
    assert by_sha[hashlib.sha256(ONE).hexdigest()].upload_id is not None
    two = by_sha[hashlib.sha256(TWO).hexdigest()]
    assert (two.upload_id, two.bytes, two.content_type, two.pages) == (None, len(TWO), PDF, 1)


@pytest.mark.parametrize(
    "over",
    [
        {"bytes": 0},
        {"bytes": 100 * 1024 * 1024 + 1},
        {"contentType": "application/zip"},
        {"contentType": "text/html"},
        {"bytes": True},
        {"pages": "1"},
        {"pages": True},
    ],
)
def test_needed_files_refuses_a_row_no_file_could_match(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    over: dict[str, Any],
) -> None:
    with sm() as s:
        _refused(
            "invalid",
            422,
            lambda: release_files.needed_files(s, store, {"corpus_files": [_row(ONE, **over)]}),
        )


def test_needed_files_refuses_more_than_the_release_limit(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows: dict[Any, Any] = {"corpus_files": [_row(ONE), _row(TWO)]}
    monkeypatch.setattr(release_files, "RELEASE_MAX_FILES", 2)
    with sm() as s:
        assert len(release_files.needed_files(s, store, rows)) == 2  # the limit itself is fine
    monkeypatch.setattr(release_files, "RELEASE_MAX_FILES", 1)
    with sm() as s:
        _refused("too_large", 413, lambda: release_files.needed_files(s, store, rows))


# ---------------------------------------------------------------------------
# Review round: disk, bundle reads, slow checks, locks, stale attempts.
# ---------------------------------------------------------------------------


def test_the_copy_is_deleted_before_the_check_reads_the_object(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    seen: list[list[str]] = []
    store.hooks["before_download_to"] = lambda _path, _area: seen.append(
        sorted(p.name for p in tmp_path.rglob("*") if p.is_file())
    )
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))

    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"

    assert [len(names) for names in seen] == [1]  # the re-read only: the copy is gone
    assert list(tmp_path.iterdir()) == []


def test_staging_parses_the_bundle_once(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loads: list[uuid.UUID] = []
    real = release_files.load_rows

    def counting(session: Session, transfer_id: uuid.UUID, **kwargs: Any) -> Any:
        loads.append(transfer_id)
        return real(session, transfer_id, **kwargs)

    monkeypatch.setattr(release_files, "load_rows", counting)
    one, two = staging.add(ONE), staging.add(TWO)
    view = _transfer(sm, admin, _row(ONE), _row(TWO, pages=1, filename="two.pdf"))

    for sha in (one, two, one):
        assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"

    assert loads == [view.id]
    with sm() as s:
        facts = s.execute(
            sa.text(
                "SELECT bytes, content_type, pages, filename FROM release_files"
                " WHERE transfer_id = :t AND sha256 = :s"
            ),
            {"t": view.id, "s": two},
        ).one()
    assert tuple(facts) == (len(TWO), PDF, 1, "two.pdf")


def test_a_check_that_times_out_says_so(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def slow(*_a: Any, **_k: Any) -> Any:
        raise SandboxTimeout("extract gave no answer within 30 s", "timeout")

    monkeypatch.setattr(uploads, "verify_file", slow)
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))

    _refused("too_slow_here", 503, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))

    files = _files(sm, view)
    assert (files[sha]["status"], files[sha]["error"]) == ("needed", None)
    assert (files[sha]["upload_status"], files[sha]["lease_until"]) == ("open", None)
    assert store.objects == {}


def test_a_crashed_check_is_an_ordinary_retry(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def crash(*_a: Any, **_k: Any) -> Any:
        raise SandboxFailure("extract died", "crash")

    monkeypatch.setattr(uploads, "verify_file", crash)
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    _refused("copy_failed", 503, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))


@pytest.fixture
def short_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(release_files, "_LOCK_TIMEOUT", "SET LOCAL lock_timeout = '50ms'")


def test_a_locked_file_row_is_busy(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    short_lock: None,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    _refused("link_refused", 422, lambda: _stage(sm, store, view, admin, sha, "https://x.test/"))
    holder = sm()
    try:
        holder.execute(sa.text("SELECT 1 FROM release_files FOR UPDATE"))
        _refused("busy_retry", 409, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))
    finally:
        holder.rollback()
        holder.close()
    assert staging.requests == []
    assert _uploads(sm) == []


def test_a_locked_attempt_at_rejection_is_busy(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
    short_lock: None,
) -> None:
    sha = staging.add(ONE)
    staging.files[sha] = ONE[:-1] + bytes([ONE[-1] ^ 1])
    view = _transfer(sm, admin, _row(ONE))
    holder = sm()

    def lock_attempt() -> None:
        holder.execute(sa.text("SELECT 1 FROM corpus_uploads FOR UPDATE"))

    staging.during = lock_attempt
    try:
        _refused("busy_retry", 409, lambda: _stage(sm, store, view, admin, sha, staging.link(sha)))
    finally:
        holder.rollback()
        holder.close()
    files = _files(sm, view)
    assert (files[sha]["status"], files[sha]["error"]) == ("needed", None)
    assert files[sha]["upload_status"] == "verifying"  # its lease runs out; a retry takes over


def test_promote_marks_only_the_attempt_it_promoted(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"

    def restaged(_src: str, _dest: str) -> None:  # another attempt replaced it meanwhile
        with sm.begin() as s:
            s.execute(
                sa.text(
                    "WITH n AS (INSERT INTO corpus_uploads (id, sha256, bytes, filename,"
                    " content_type, object_path, status, expires_at, created_by)"
                    " SELECT gen_random_uuid(), sha256, bytes, filename, content_type,"
                    " 'release/other', 'open', expires_at, created_by FROM corpus_uploads"
                    " RETURNING id) UPDATE release_files SET upload_id = (SELECT id FROM n)"
                )
            )

    store.hooks["before_promote"] = restaged

    assert _promote(sm, store, view) == 0

    assert _files(sm, view)[sha]["status"] == "staged"


def test_expiring_an_old_attempt_leaves_the_current_one_staged(
    sm: sessionmaker[Session],  # noqa: F811
    store: Production,
    staging: Staging,
    admin: uuid.UUID,
) -> None:
    sha = staging.add(ONE)
    view = _transfer(sm, admin, _row(ONE))
    assert _stage(sm, store, view, admin, sha, staging.link(sha)) == "staged"

    with sm.begin() as s:
        release_files._expire(s, view.id, sha, uuid.uuid4())

    files = _files(sm, view)
    assert (files[sha]["status"], files[sha]["upload_status"]) == ("staged", "verified")


@pytest.mark.parametrize(("wait", "left"), [(30.0, 0.2), (0.2, 60.0)])
def test_the_slot_waits_no_longer_than_its_cap(
    monkeypatch: pytest.MonkeyPatch, wait: float, left: float
) -> None:
    monkeypatch.setattr(uploads, "PROCESS_LOCK_WAIT_SECONDS", wait)
    assert uploads._FINALIZE_LOCK.acquire(timeout=1)
    try:
        start = time.monotonic()
        with pytest.raises(AdminError) as caught, uploads.process_slot(time.monotonic() + left):
            pass  # pragma: no cover - the slot is taken
        assert (caught.value.code, caught.value.status) == ("busy_retry", 409)
        assert time.monotonic() - start < 2
    finally:
        uploads._FINALIZE_LOCK.release()
