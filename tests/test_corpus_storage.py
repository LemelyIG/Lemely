"""The corpus store: private, create-only, and unable to delete from the corpus bucket.

The GCS half runs the real ``google-cloud-storage`` client over a fake HTTP
session (:class:`_FakeGcs`), so these tests judge the requests that would reach
Google (method, path, generation parameters, headers), not which SDK method was
called. The fake keeps two buckets of generation-numbered objects and enforces
the generation preconditions the way the JSON API documents them.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import parse_qs, unquote, urlsplit

import google_crc32c
import pytest
import requests
from google.auth.credentials import AnonymousCredentials
from google.cloud import storage

from lemely.io.storage import (
    CORPUS_LIST_PAGE,
    CORPUS_SIGNED_READ_SECONDS,
    CorpusObjectTooLargeError,
    CorpusStore,
    StorageObjectNotFoundError,
)
from lemely.io.storage_gcs import GcsCorpusStore, GcsStorageBackend
from lemely.io.storage_local import LocalCorpusStore
from lemely.runtime.config import StorageSettings
from lemely.runtime.errors import ExternalServiceError, LemelyError
from tests.storage_fakes import FakeCorpusStore

_CORPUS = "proj-1234-corpus-staging"
_UPLOADS = "proj-1234-corpus-uploads-staging"
_NUMBER = 123456789012
_SRC = "0f8fad5b-d9cb-469f-a165-70867728950e"
_DEST = "sha256/ab/abcdef"
_PDF = b"%PDF-1.7 corpus"


@dataclass
class _Object:
    data: bytes
    generation: int
    content_type: str = "application/pdf"

    def resource(self, bucket: str, name: str) -> dict[str, Any]:
        digest = google_crc32c.value(self.data).to_bytes(4, "big")
        return {
            "bucket": bucket,
            "name": name,
            "generation": str(self.generation),
            "size": str(len(self.data)),
            "crc32c": base64.b64encode(digest).decode("ascii"),
            "contentType": self.content_type,
            "timeCreated": "2026-10-01T08:30:00.000Z",
        }


def _private_bucket(
    prevention: str | None = "enforced", *, uniform: bool = True, owner: int | None = _NUMBER
) -> dict[str, Any]:
    iam: dict[str, Any] = {"uniformBucketLevelAccess": {"enabled": uniform}}
    if prevention is not None:
        iam["publicAccessPrevention"] = prevention
    resource: dict[str, Any] = {"iamConfiguration": iam}
    if owner is not None:
        resource["projectNumber"] = str(owner)
    return resource


@dataclass
class _Request:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    body: Any
    timeout: Any = None


@dataclass
class _FakeGcs(requests.Session):
    """A ``requests`` session that answers the JSON API calls the store makes."""

    buckets: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {_CORPUS: _private_bucket(), _UPLOADS: _private_bucket()}
    )
    objects: dict[tuple[str, str], _Object] = field(default_factory=dict)
    log: list[_Request] = field(default_factory=list)
    rewrite_calls: int = 1  # how many calls a rewrite takes
    overwrite_status: int = 412  # what GCS says when the destination already exists
    before_rewrite: Callable[[], None] | None = None
    rewrite_unavailable: bool = False  # answer every rewrite 503, which the client retries

    def __post_init__(self) -> None:
        super().__init__()
        self.is_mtls = False

    def put(self, bucket: str, name: str, data: bytes, generation: int = 11) -> int:
        self.objects[(bucket, name)] = _Object(data, generation)
        return generation

    def _multipart(self, method: str, url: str, raw: bytes) -> requests.Response:
        """A one-shot upload (``put_new``): honours ``ifGenerationMatch=0``."""
        split = urlsplit(url)
        query = {k: v[0] for k, v in parse_qs(split.query).items()}
        bucket = split.path.split("/b/", 1)[1].split("/", 1)[0]
        boundary = raw.split(b"\r\n", 1)[0]
        parts = [p for p in raw.split(boundary) if p.strip(b"-\r\n")]
        metadata = json.loads(parts[0].split(b"\r\n\r\n", 1)[1])
        data = parts[1].split(b"\r\n\r\n", 1)[1].removesuffix(b"\r\n")
        name = metadata["name"]
        self.log.append(
            _Request(method=method, path=split.path, query=query, headers={}, body=None)
        )
        response = requests.Response()
        response.url = url
        response.request = requests.Request(method, url).prepare()
        response.headers["Content-Type"] = "application/json"
        if query.get("ifGenerationMatch") == "0" and (bucket, name) in self.objects:
            response.status_code = 412
            response._content = json.dumps({"error": {"code": 412, "message": "exists"}}).encode()
            return response
        self.put(bucket, name, data, generation=55)
        self.objects[(bucket, name)].content_type = metadata.get("contentType", "")
        response.status_code = 200
        response._content = json.dumps(self.objects[(bucket, name)].resource(bucket, name)).encode()
        return response

    def mutations(self, bucket: str) -> list[_Request]:
        return [r for r in self.log if r.method != "GET" and f"/b/{bucket}/" in r.path + "/"]

    # -- HTTP ---------------------------------------------------------------

    def request(self, method: str, url: str, **kwargs: Any) -> requests.Response:  # type: ignore[override]
        split = urlsplit(url)
        data = kwargs.get("data")
        if "uploadType=multipart" in split.query:
            return self._multipart(method, url, kwargs["data"])
        headers = dict(kwargs.get("headers") or {})
        seen = _Request(
            method=method,
            path=split.path,
            query={k: v[0] for k, v in parse_qs(split.query).items()},
            headers={str(k): str(v) for k, v in headers.items()},
            body=json.loads(data) if data else None,
            timeout=kwargs.get("timeout"),
        )
        self.log.append(seen)
        status, payload, extra = self._answer(seen)
        response = requests.Response()
        response.status_code = status
        response.url = url
        response.request = requests.Request(method, url).prepare()
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        response.raw = _Raw(raw)
        response.headers.update(extra)
        if not isinstance(payload, bytes):
            response.headers["Content-Type"] = "application/json"
        return response

    def _answer(self, r: _Request) -> tuple[int, Any, dict[str, str]]:
        parts = [unquote(p) for p in r.path.split("/") if p]
        if parts[0] == "upload":
            return (
                200,
                {},
                {"location": "https://storage.googleapis.com/upload/session?upload_id=1"},
            )
        at = parts.index("b")
        bucket = parts[at + 1]
        if len(parts) == at + 2:
            if bucket not in self.buckets:
                return 404, _error(404), {}
            return 200, {"name": bucket, **self.buckets[bucket]}, {}
        if len(parts) == at + 3:  # objects.list, paged by name
            return 200, self._list(bucket, r.query), {}
        name = parts[at + 3]
        if "rewriteTo" in parts:
            to = parts.index("rewriteTo")
            return (*self._rewrite(r, (bucket, name), (parts[to + 2], parts[to + 4])), {})
        found = self.objects.get((bucket, name))
        wanted = r.query.get("generation")
        if found is None or (wanted is not None and int(wanted) != found.generation):
            return 404, _error(404), {}
        if r.method == "DELETE":
            match = r.query.get("ifGenerationMatch")
            if match is not None and int(match) != found.generation:
                return 412, _error(412), {}
            del self.objects[(bucket, name)]
            return 204, b"", {}
        if r.query.get("alt") == "media":
            return 200, found.data, {"Content-Length": str(len(found.data))}
        return 200, found.resource(bucket, name), {}

    def _list(self, bucket: str, query: dict[str, str]) -> dict[str, Any]:
        size = int(query.get("maxResults", "1000"))
        names = sorted(n for b, n in self.objects if b == bucket and n > query.get("pageToken", ""))
        page = names[:size]
        listed: dict[str, Any] = {
            "items": [self.objects[(bucket, n)].resource(bucket, n) for n in page]
        }
        if len(names) > size:
            listed["nextPageToken"] = page[-1]
        return listed

    def _rewrite(self, r: _Request, src: tuple[str, str], dest: tuple[str, str]) -> tuple[int, Any]:
        if self.before_rewrite is not None:
            self.before_rewrite()
        if self.rewrite_unavailable:
            return 503, _error(503)
        source = self.objects.get(src)
        wanted = r.query.get("sourceGeneration")
        if source is None or (wanted is not None and int(wanted) != source.generation):
            return 404, _error(404)
        if dest in self.objects and r.query.get("ifGenerationMatch") == "0":
            return self.overwrite_status, _error(self.overwrite_status)
        calls = int(r.query.get("rewriteToken", "0")) + 1
        total = len(source.data)
        progress = {"totalBytesRewritten": "1", "objectSize": str(total)}
        if calls < self.rewrite_calls:
            return 200, {**progress, "done": False, "rewriteToken": str(calls)}
        copied = _Object(source.data, 77, (r.body or {}).get("contentType", ""))
        self.objects[dest] = copied
        return 200, {**progress, "done": True, "resource": copied.resource(*dest)}


class _Raw(io.BytesIO):
    """The little of urllib3's response that a (raw) streamed download reads."""

    headers: ClassVar[dict[str, str]] = {}

    def stream(self, size: int = 1024, decode_content: bool | None = None) -> Any:
        # urllib3 inflates a gzip body only when asked to.
        if decode_content and self.getvalue().startswith(b"\x1f\x8b"):
            yield gzip.decompress(self.read())
            return
        while chunk := self.read(size):
            yield chunk

    def release_conn(self) -> None: ...


def _error(code: int) -> dict[str, Any]:
    return {"error": {"code": code, "message": f"fake {code}"}}


def _gcs_store(
    gcs: _FakeGcs,
    *,
    corpus: str = _CORPUS,
    uploads: str = _UPLOADS,
    number: int | None = _NUMBER,
    others: tuple[str, ...] = (),
) -> GcsCorpusStore:
    client = storage.Client(project="proj-1234", credentials=AnonymousCredentials(), _http=gcs)
    return GcsCorpusStore(
        corpus_bucket=corpus,
        uploads_bucket=uploads,
        project_number=number,
        other_buckets=others,
        signs_copies=True,  # lets signed_copy reach the bucket checks below
        _client=client,
    )


@pytest.fixture
def gcs() -> _FakeGcs:
    return _FakeGcs()


_OPS: dict[str, Callable[[CorpusStore], object]] = {
    "start_upload": lambda s: s.start_upload(
        _SRC, size=3, content_type="application/pdf", origin=None
    ),
    "stat": lambda s: s.stat(_SRC),
    "stat_corpus": lambda s: s.stat(_DEST, area="corpus"),
    "download_to": lambda s: s.download_to(_SRC, io.BytesIO(), generation=11, max_bytes=99),
    "promote": lambda s: s.promote(_SRC, _DEST, generation=11),
    "discard": lambda s: s.discard(_SRC, generation=11),
    "signed_read": lambda s: s.signed_read(_DEST, filename="a.pdf", content_type="application/pdf"),
    "signed_copy": lambda s: s.signed_copy(_DEST),
    "list_objects": lambda s: s.list_objects(),
    "put_new": lambda s: s.put_new(
        _SRC + ".new", io.BytesIO(b"abc"), size=3, content_type="application/pdf"
    ),
}


# ---------------------------------------------------------------------------
# promote
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [412, 403])
def test_promote_never_overwrites(gcs: _FakeGcs, status: int) -> None:
    """An existing canonical object is left alone, whichever refusal GCS picks.

    The runtime account has no ``storage.objects.delete`` on the corpus bucket, and GCS does not
    document whether the missing permission (403) or the failed precondition (412) wins.
    """
    gcs.overwrite_status = status
    gcs.put(_UPLOADS, _SRC, b"new")
    gcs.put(_CORPUS, _DEST, b"original", generation=5)

    assert _gcs_store(gcs).promote(_SRC, _DEST, generation=11) is False

    assert gcs.objects[(_CORPUS, _DEST)] == _Object(b"original", 5)
    (rewrite,) = gcs.mutations(_UPLOADS)
    assert rewrite.query["ifGenerationMatch"] == "0"


def test_promote_pins_the_source_generation(gcs: _FakeGcs) -> None:
    gcs.put(_UPLOADS, _SRC, _PDF)

    assert _gcs_store(gcs).promote(_SRC, _DEST, generation=11) is True

    (rewrite,) = [r for r in gcs.log if "rewriteTo" in r.path]
    assert rewrite.query["sourceGeneration"] == "11"
    assert rewrite.query["ifSourceGenerationMatch"] == "11"
    assert rewrite.query["ifGenerationMatch"] == "0"
    assert gcs.objects[(_CORPUS, _DEST)].data == _PDF
    # No `retention` in the body (that needs setRetention), and the stored type is inert.
    assert rewrite.body == {"contentType": "application/octet-stream"}


def test_promote_refuses_a_source_replaced_after_verification(gcs: _FakeGcs) -> None:
    gcs.put(_UPLOADS, _SRC, b"swapped", generation=12)

    with pytest.raises(StorageObjectNotFoundError):
        _gcs_store(gcs).promote(_SRC, _DEST, generation=11)

    assert (_CORPUS, _DEST) not in gcs.objects


def test_promote_source_precondition_failure_is_not_reported_as_existing(gcs: _FakeGcs) -> None:
    """A 412 with no destination object means the source changed, never "already there"."""
    gcs.put(_UPLOADS, _SRC, _PDF)
    gcs.put(_CORPUS, _DEST, b"x")
    store = _gcs_store(gcs)
    original = gcs._rewrite

    def _refuse(*args: Any) -> tuple[int, Any]:
        answer = original(*args)
        del gcs.objects[(_CORPUS, _DEST)]
        return answer

    gcs._rewrite = _refuse  # type: ignore[method-assign]
    with pytest.raises(StorageObjectNotFoundError):
        store.promote(_SRC, _DEST, generation=11)


def test_promote_forbidden_without_a_destination_is_an_error(gcs: _FakeGcs) -> None:
    gcs.put(_UPLOADS, _SRC, _PDF)
    gcs._rewrite = lambda *_: (403, _error(403))  # type: ignore[method-assign]
    with pytest.raises(ExternalServiceError):
        _gcs_store(gcs).promote(_SRC, _DEST, generation=11)


def test_promote_follows_the_rewrite_token_with_every_precondition(gcs: _FakeGcs) -> None:
    gcs.rewrite_calls = 3
    gcs.put(_UPLOADS, _SRC, _PDF)

    assert _gcs_store(gcs).promote(_SRC, _DEST, generation=11) is True

    rewrites = [r for r in gcs.log if "rewriteTo" in r.path]
    assert [r.query.get("rewriteToken") for r in rewrites] == [None, "1", "2"]
    assert {r.query["sourceGeneration"] for r in rewrites} == {"11"}
    assert {r.query["ifGenerationMatch"] for r in rewrites} == {"0"}


def test_promote_stops_when_its_time_is_up(gcs: _FakeGcs) -> None:
    """A slow rewrite is cut at the caller's budget, and no call may outlast it."""
    gcs.rewrite_calls = 10**9
    gcs.before_rewrite = lambda: time.sleep(0.05)
    gcs.put(_UPLOADS, _SRC, _PDF)
    started = time.monotonic()
    with pytest.raises(ExternalServiceError, match="did not finish"):
        _gcs_store(gcs).promote(_SRC, _DEST, generation=11, timeout=0.3)
    assert time.monotonic() - started < 1.5
    rewrites = [r for r in gcs.log if "rewriteTo" in r.path]
    assert 1 <= len(rewrites) < 20
    assert all(0 < _seconds(r.timeout) <= 0.3 for r in rewrites)


def test_promote_retries_stop_when_its_time_is_up(gcs: _FakeGcs) -> None:
    """GCS retries a 503 for two minutes by default; a budgeted promote stops at its budget."""
    gcs.rewrite_unavailable = True
    gcs.put(_UPLOADS, _SRC, _PDF)
    started = time.monotonic()
    with pytest.raises(ExternalServiceError):
        _gcs_store(gcs).promote(_SRC, _DEST, generation=11, timeout=1.0)
    assert time.monotonic() - started < 6.0
    assert len([r for r in gcs.log if "rewriteTo" in r.path]) >= 2  # it did retry


def test_promote_without_a_budget_keeps_the_per_call_timeout(gcs: _FakeGcs) -> None:
    gcs.put(_UPLOADS, _SRC, _PDF)
    assert _gcs_store(gcs).promote(_SRC, _DEST, generation=11) is True
    (rewrite,) = [r for r in gcs.log if "rewriteTo" in r.path]
    assert _seconds(rewrite.timeout) == 60.0


class _Clock:
    """``storage_gcs.time`` stand-in: time moves only when a test (or a sleep) moves it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    from lemely.io import storage_gcs

    fake = _Clock()
    monkeypatch.setattr(storage_gcs, "time", fake)
    return fake


def _dest_lookups(gcs: _FakeGcs) -> list[_Request]:
    return [r for r in gcs.log if r.method == "GET" and r.path.endswith(_DEST.replace("/", "%2F"))]


@pytest.mark.parametrize("status", [403, 412])
def test_a_late_conflict_lookup_gets_only_what_is_left(
    gcs: _FakeGcs, clock: _Clock, status: int
) -> None:
    """A 403/412 near the deadline: the destination lookup is bounded by what is left."""
    gcs.overwrite_status = status
    gcs.put(_UPLOADS, _SRC, _PDF)
    gcs.put(_CORPUS, _DEST, _PDF)
    gcs.before_rewrite = lambda: clock.sleep(9.5)
    assert _gcs_store(gcs).promote(_SRC, _DEST, generation=11, timeout=10.0) is False
    (lookup,) = _dest_lookups(gcs)
    assert 0 < _seconds(lookup.timeout) <= 0.5


@pytest.mark.parametrize("status", [403, 412])
def test_a_conflict_past_the_deadline_is_not_looked_up(
    gcs: _FakeGcs, clock: _Clock, status: int
) -> None:
    gcs.overwrite_status = status
    gcs.put(_UPLOADS, _SRC, _PDF)
    gcs.put(_CORPUS, _DEST, _PDF)
    gcs.before_rewrite = lambda: clock.sleep(10.5)
    with pytest.raises(ExternalServiceError, match="did not finish"):
        _gcs_store(gcs).promote(_SRC, _DEST, generation=11, timeout=10.0)
    assert not _dest_lookups(gcs)


def test_the_bucket_checks_count_against_the_promote_budget(gcs: _FakeGcs) -> None:
    gcs.put(_UPLOADS, _SRC, _PDF)
    assert _gcs_store(gcs).promote(_SRC, _DEST, generation=11, timeout=5.0) is True
    checks = [
        r for r in gcs.log if r.path.rstrip("/").endswith((f"/b/{_CORPUS}", f"/b/{_UPLOADS}"))
    ]
    assert len(checks) == 2
    assert all(0 < _seconds(r.timeout) <= 5.0 for r in checks)


def test_each_retried_rewrite_gets_only_what_is_left(gcs: _FakeGcs, clock: _Clock) -> None:
    """The SDK's retry reuses the first attempt's timeout; a budgeted promote may not."""
    gcs.rewrite_unavailable = True
    gcs.put(_UPLOADS, _SRC, _PDF)
    started = clock.now

    def slow() -> None:
        clock.sleep(0.3)

    gcs.before_rewrite = slow
    with pytest.raises(ExternalServiceError):
        _gcs_store(gcs).promote(_SRC, _DEST, generation=11, timeout=1.0)
    rewrites = [r for r in gcs.log if "rewriteTo" in r.path]
    timeouts = [_seconds(r.timeout) for r in rewrites]
    assert len(timeouts) >= 2
    assert timeouts == sorted(timeouts, reverse=True)
    assert timeouts[0] <= 1.0
    assert timeouts[1] < timeouts[0]
    assert clock.now - started <= 1.0 + 0.3  # the last attempt started inside the budget


def _seconds(timeout: Any) -> float:
    """``requests`` timeouts may be one number or a (connect, read) pair."""
    return float(max(timeout) if isinstance(timeout, tuple) else timeout)


def test_promote_gives_up_on_an_endless_rewrite(gcs: _FakeGcs) -> None:
    gcs.rewrite_calls = 10**9
    gcs.put(_UPLOADS, _SRC, _PDF)
    with pytest.raises(ExternalServiceError, match="did not finish"):
        _gcs_store(gcs).promote(_SRC, _DEST, generation=11)


# ---------------------------------------------------------------------------
# discard, and no delete on the corpus bucket
# ---------------------------------------------------------------------------


def test_discard_only_touches_the_uploads_bucket(gcs: _FakeGcs) -> None:
    """Even for a key that exists in both buckets, only the uploads copy goes."""
    gcs.put(_UPLOADS, _DEST, b"bad upload")
    gcs.put(_CORPUS, _DEST, _PDF)
    store = _gcs_store(gcs)

    store.discard(_DEST, generation=11)
    store.discard(_DEST, generation=11)  # already gone: not an error

    assert (_UPLOADS, _DEST) not in gcs.objects
    assert gcs.objects[(_CORPUS, _DEST)].data == _PDF
    deletes = [r for r in gcs.log if r.method == "DELETE"]
    assert deletes
    for r in deletes:
        assert f"/b/{_UPLOADS}/o/" in r.path
        assert r.query["generation"] == r.query["ifGenerationMatch"] == "11"


def test_discard_leaves_a_newer_generation(gcs: _FakeGcs) -> None:
    gcs.put(_UPLOADS, _SRC, b"newer", generation=12)
    _gcs_store(gcs).discard(_SRC, generation=11)
    assert gcs.objects[(_UPLOADS, _SRC)].data == b"newer"


def test_no_operation_deletes_from_the_corpus_bucket(gcs: _FakeGcs) -> None:
    gcs.put(_UPLOADS, _SRC, _PDF)
    store = _gcs_store(gcs)
    for name in sorted(set(_OPS) - {"signed_read", "signed_copy"}):  # signing needs a key
        if name != "discard":
            gcs.objects.setdefault((_UPLOADS, _SRC), _Object(_PDF, 11))
        _OPS[name](store)
    assert not [r for r in gcs.mutations(_CORPUS) if r.method in {"DELETE", "PATCH", "PUT"}]
    public = {n for n in dir(CorpusStore) if not n.startswith("_")}
    assert public == {
        "start_upload",
        "stat",
        "download_to",
        "promote",
        "discard",
        "signed_read",
        "signed_copy",
        "put_new",
        "list_objects",
    }


# ---------------------------------------------------------------------------
# start_upload, stat, download_to
# ---------------------------------------------------------------------------


def test_start_upload_opens_a_create_only_session_for_the_origin(gcs: _FakeGcs) -> None:
    url = _gcs_store(gcs).start_upload(
        _SRC, size=1234, content_type="application/pdf", origin="https://admin.lemelyig.com"
    )

    assert url.startswith("https://storage.googleapis.com/upload/")
    session = gcs.log[-1]
    assert session.method == "POST"
    assert session.path == f"/upload/storage/v1/b/{_UPLOADS}/o"
    assert session.query == {"uploadType": "resumable", "ifGenerationMatch": "0"}
    headers = {k.lower(): v for k, v in session.headers.items()}
    assert headers["origin"] == "https://admin.lemelyig.com"
    assert headers["x-upload-content-type"] == "application/pdf"
    assert headers["x-upload-content-length"] == "1234"
    assert session.body["name"] == _SRC


def test_start_upload_without_an_origin_sends_none(gcs: _FakeGcs) -> None:
    _OPS["start_upload"](_gcs_store(gcs))
    assert "origin" not in {k.lower() for k in gcs.log[-1].headers}


def test_stat_reports_the_generation_size_and_checksum(gcs: _FakeGcs) -> None:
    store = _gcs_store(gcs)
    assert store.stat(_SRC) is None
    gcs.put(_UPLOADS, _SRC, _PDF)
    found = store.stat(_SRC)
    assert found is not None
    assert (found.generation, found.size) == (11, len(_PDF))
    assert found.crc32c == gcs.objects[(_UPLOADS, _SRC)].resource("", "")["crc32c"]
    assert store.stat(_SRC, area="corpus") is None


def test_download_pins_the_generation_and_returns_the_sha256(gcs: _FakeGcs) -> None:
    gcs.put(_UPLOADS, _SRC, _PDF)
    dest = io.BytesIO()
    digest = _gcs_store(gcs).download_to(_SRC, dest, generation=11, max_bytes=len(_PDF))
    assert digest == hashlib.sha256(_PDF).hexdigest()
    assert dest.getvalue() == _PDF
    assert gcs.log[-1].query["generation"] == "11"

    gcs.put(_UPLOADS, _SRC, b"swapped", generation=12)
    with pytest.raises(StorageObjectNotFoundError):
        _gcs_store(gcs).download_to(_SRC, io.BytesIO(), generation=11, max_bytes=99)


def test_download_reads_the_corpus_bucket_when_asked(gcs: _FakeGcs) -> None:
    gcs.put(_CORPUS, _DEST, _PDF)
    digest = _gcs_store(gcs).download_to(
        _DEST, io.BytesIO(), generation=11, max_bytes=99, area="corpus"
    )
    assert digest == hashlib.sha256(_PDF).hexdigest()


def test_download_stops_past_max_bytes(gcs: _FakeGcs) -> None:
    """Counted while streaming: what is over the limit is never written."""
    gcs.put(_UPLOADS, _SRC, b"x" * 100_000)
    dest = io.BytesIO()
    with pytest.raises(CorpusObjectTooLargeError):
        _gcs_store(gcs).download_to(_SRC, dest, generation=11, max_bytes=99_999)
    assert len(dest.getvalue()) <= 99_999
    # Not an outage, so it must not read as a retryable storage failure.
    assert issubclass(CorpusObjectTooLargeError, LemelyError)
    assert not issubclass(CorpusObjectTooLargeError, ExternalServiceError)


def test_network_failure_is_an_external_service_error(gcs: _FakeGcs) -> None:
    def _refuse(*_: Any, **__: Any) -> Any:
        raise requests.exceptions.InvalidSchema("no route")

    store = _gcs_store(gcs)
    store.stat(_SRC)
    gcs.request = _refuse  # type: ignore[method-assign]
    with pytest.raises(ExternalServiceError):
        store.stat(_SRC)


def test_a_gzip_upload_is_read_as_stored_never_inflated(gcs: _FakeGcs) -> None:
    """Inflating would hash bytes that are not the ones promoted, and allow a zip bomb."""
    stored = gzip.compress(b"%PDF" + b"0" * 50_000)
    gcs.put(_UPLOADS, _SRC, stored)
    dest = io.BytesIO()
    digest = _gcs_store(gcs).download_to(_SRC, dest, generation=11, max_bytes=len(stored))
    assert dest.getvalue() == stored
    assert digest == hashlib.sha256(stored).hexdigest()


def test_a_connection_lost_mid_download_is_an_external_service_error(
    gcs: _FakeGcs, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The raw stream raises urllib3's errors, which are not ``requests``' ones."""
    from urllib3.exceptions import ProtocolError

    def _cut(*_: Any, **__: Any) -> Any:
        raise ProtocolError("connection reset")

    gcs.put(_UPLOADS, _SRC, _PDF)
    store = _gcs_store(gcs)
    store.stat(_SRC)
    monkeypatch.setattr("google.cloud.storage.Blob._do_download", _cut)
    with pytest.raises(ExternalServiceError):
        store.download_to(_SRC, io.BytesIO(), generation=11, max_bytes=99)


# ---------------------------------------------------------------------------
# The buckets must be private, ours, and two
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("op", sorted(_OPS))
@pytest.mark.parametrize(
    ("broken", "said"),
    [
        (_private_bucket("inherited"), "public access prevention"),
        (_private_bucket(None), "public access prevention"),
        (_private_bucket(uniform=False), "uniform bucket-level access"),
        (_private_bucket(owner=987654321098), "belongs to project number 987654321098"),
        (_private_bucket(owner=None), "reports no owning project number"),
    ],
)
def test_placeholder_public_or_foreign_bucket_is_refused(
    gcs: _FakeGcs, op: str, broken: dict[str, Any], said: str
) -> None:
    gcs.put(_UPLOADS, _SRC, _PDF)
    gcs.buckets = {_CORPUS: broken, _UPLOADS: broken}
    store = _gcs_store(gcs)
    for _ in range(2):  # a refusal is not remembered
        with pytest.raises(ExternalServiceError, match=said):
            _OPS[op](store)
    assert all(r.path.endswith((_CORPUS, _UPLOADS)) for r in gcs.log)
    assert len(gcs.log) == 2


@pytest.mark.parametrize("op", sorted(_OPS))
@pytest.mark.parametrize("spell", [str, lambda n: f" {n} ", str.upper])
def test_placeholder_names_and_unset_number_are_refused_without_a_read(
    gcs: _FakeGcs, op: str, spell: Callable[[str], str]
) -> None:
    defaults = StorageSettings()
    store = _gcs_store(
        gcs,
        corpus=spell(defaults.corpus_bucket),
        uploads=spell(defaults.corpus_uploads_bucket),
    )
    with pytest.raises(
        ExternalServiceError, match=r"LEMELY_STORAGE__CORPUS\w*_BUCKET.*placeholder"
    ):
        _OPS[op](store)
    with pytest.raises(ExternalServiceError, match="LEMELY_STORAGE__GCS_PROJECT_NUMBER"):
        _OPS[op](_gcs_store(gcs, number=None))
    assert gcs.log == []


def test_promote_checks_both_buckets(gcs: _FakeGcs) -> None:
    gcs.put(_UPLOADS, _SRC, _PDF)
    gcs.buckets[_CORPUS] = _private_bucket(owner=1)
    with pytest.raises(ExternalServiceError, match=_CORPUS):
        _OPS["promote"](_gcs_store(gcs))
    gcs.buckets = {_CORPUS: _private_bucket(), _UPLOADS: _private_bucket("inherited")}
    with pytest.raises(ExternalServiceError, match=_UPLOADS):
        _OPS["promote"](_gcs_store(gcs))
    assert (_CORPUS, _DEST) not in gcs.objects


def test_a_passed_check_is_remembered_per_bucket(gcs: _FakeGcs) -> None:
    store = _gcs_store(gcs)
    for _ in range(3):
        store.stat(_SRC)
        store.stat(_DEST, area="corpus")
    reads = [r.path.rsplit("/", 1)[1] for r in gcs.log if "/o/" not in r.path]
    assert sorted(reads) == [_CORPUS, _UPLOADS]


def test_missing_bucket_names_the_bootstrap(gcs: _FakeGcs) -> None:
    gcs.buckets = {}
    with pytest.raises(ExternalServiceError, match="gcp-bootstrap"):
        _gcs_store(gcs).stat(_SRC)


@pytest.mark.parametrize("op", sorted(_OPS))
@pytest.mark.parametrize("same", [_CORPUS, f" {_CORPUS} ", _CORPUS.upper()])
def test_same_bucket_for_both_is_refused(gcs: _FakeGcs, tmp_path: Path, op: str, same: str) -> None:
    """One bucket for both would let a discard remove a verified file."""
    stores: list[CorpusStore] = [
        _gcs_store(gcs, uploads=same),
        LocalCorpusStore(tmp_path, corpus_bucket=_CORPUS, uploads_bucket=same),
    ]
    for store in stores:
        with pytest.raises(ExternalServiceError, match="different buckets"):
            _OPS[op](store)
    assert gcs.log == []


@pytest.mark.parametrize("op", sorted(_OPS))
@pytest.mark.parametrize("shared", [_CORPUS, _UPLOADS])
def test_a_bucket_shared_with_scans_avatars_or_evidence_is_refused(
    gcs: _FakeGcs, tmp_path: Path, op: str, shared: str
) -> None:
    """Those buckets have their own delete rules and deleters."""
    stores: list[CorpusStore] = [
        _gcs_store(gcs, others=("scans", shared)),
        LocalCorpusStore(
            tmp_path, corpus_bucket=_CORPUS, uploads_bucket=_UPLOADS, other_buckets=(shared,)
        ),
    ]
    for store in stores:
        with pytest.raises(ExternalServiceError, match="different buckets"):
            _OPS[op](store)
    assert gcs.log == []


def test_other_buckets_work_when_corpus_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    """With ``gcs`` and no corpus settings the app starts and scans upload; only corpus refuses."""
    from unittest.mock import MagicMock

    from lemely.web import deps

    client = MagicMock()
    monkeypatch.setattr("google.cloud.storage.Client", lambda **_: client)
    monkeypatch.setenv("LEMELY_STORAGE__BACKEND", "gcs")
    monkeypatch.setenv("LEMELY_STORAGE__GCS_PROJECT_NUMBER", str(_NUMBER))
    for name in ("CORPUS_BUCKET", "CORPUS_UPLOADS_BUCKET"):
        monkeypatch.delenv(f"LEMELY_STORAGE__{name}", raising=False)
    deps.reset_singletons()
    try:
        corpus = deps.get_corpus_store()
        assert isinstance(corpus, GcsCorpusStore)
        assert client.mock_calls == []  # built offline
        with pytest.raises(ExternalServiceError, match="LEMELY_STORAGE__CORPUS"):
            corpus.stat(_SRC)
        client.get_bucket.assert_not_called()
        backend = deps.get_storage_backend()
        assert isinstance(backend, GcsStorageBackend)
        backend.upload(deps.get_settings().storage.bucket, "k/s.pdf", b"x", None)
        client.bucket.assert_called_once()

        # The getter hands over the other buckets, so a shared name is refused too.
        monkeypatch.setenv("LEMELY_STORAGE__CORPUS_BUCKET", _CORPUS)
        monkeypatch.setenv("LEMELY_STORAGE__CORPUS_UPLOADS_BUCKET", _UPLOADS)
        for shared in ("BUCKET", "AVATAR_BUCKET", "TUTOR_EVIDENCE_BUCKET"):
            with monkeypatch.context() as m:
                m.setenv(f"LEMELY_STORAGE__{shared}", _UPLOADS)
                deps.reset_singletons()
                with pytest.raises(ExternalServiceError, match="different buckets"):
                    deps.get_corpus_store().stat(_SRC)
    finally:
        monkeypatch.undo()
        deps.reset_singletons()


def test_get_corpus_store_is_local_by_default_and_reset() -> None:
    from lemely.web import deps

    deps.reset_singletons()
    first = deps.get_corpus_store()
    assert isinstance(first, LocalCorpusStore)
    assert deps.get_corpus_store() is first
    deps.reset_singletons()
    assert deps.get_corpus_store() is not first


# ---------------------------------------------------------------------------
# signed_read
# ---------------------------------------------------------------------------


class _Recorder:
    """Signs like GCS would: records the parameters of ``generate_signed_url``."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def __call__(self, blob: Any, **kwargs: Any) -> str:
        self.calls.append({"bucket": blob.bucket.name, "name": blob.name, **kwargs})
        return "https://signed.example/x"


@pytest.mark.parametrize(
    "filename",
    [
        "0580_s24_qp_22.pdf",
        'a"; filename="evil.html',
        "a.pdf\r\nSet-Cookie: x=1",
        "ورقة الامتحان.pdf",
        "../../etc/passwd",
        "a\x00b\x7f\u2028.pdf",
        "\ud800.pdf",
        "",
        "\r\n",
    ],
)
def test_signed_read_is_attachment_with_safe_filename(
    gcs: _FakeGcs, monkeypatch: pytest.MonkeyPatch, filename: str
) -> None:
    sign = _Recorder()
    monkeypatch.setattr(
        "google.cloud.storage.Blob.generate_signed_url", lambda blob, **k: sign(blob, **k)
    )
    store = _gcs_store(gcs)
    monkeypatch.setattr(AnonymousCredentials, "signer", object(), raising=False)

    store.signed_read(_DEST, filename=filename, content_type="application/pdf")

    (call,) = sign.calls
    assert (call["bucket"], call["name"]) == (_CORPUS, _DEST)
    assert call["version"] == "v4"
    assert call["method"] == "GET"
    assert call["expiration"].total_seconds() == CORPUS_SIGNED_READ_SECONDS == 300
    assert call["response_type"] == "application/pdf"
    disposition = call["response_disposition"]
    assert disposition.startswith('attachment; filename="')
    assert disposition.isascii()
    assert disposition.isprintable()
    assert disposition.count('"') == 2
    fallback = disposition.split('"')[1]
    # Outside the quoted name there are exactly the two parameters.
    assert disposition.replace(f'"{fallback}"', "").count(";") == 2
    encoded = disposition.split("filename*=UTF-8''")[1]
    for name in (fallback, unquote(encoded)):
        assert name
        assert not set(name) & set('/\\"\r\n\x00\x7f')
    if filename.startswith("ورقة"):
        assert unquote(encoded) == filename


# ---------------------------------------------------------------------------
# Object keys, and the local and fake stores behave like GCS
# ---------------------------------------------------------------------------


def _local(tmp_path: Path) -> LocalCorpusStore:
    return LocalCorpusStore(tmp_path, corpus_bucket=_CORPUS, uploads_bucket=_UPLOADS)


_BAD_KEYS = ["", "/abs", "../x", "a/../../x", "a//b", "a\\..\\x", "a/./b", "a\x00b", "a\nb", "é"]


@pytest.mark.parametrize("bad", _BAD_KEYS)
def test_unsafe_object_keys_are_refused(gcs: _FakeGcs, tmp_path: Path, bad: str) -> None:
    for store in (_gcs_store(gcs), _local(tmp_path), FakeCorpusStore()):
        ops: list[Callable[[], object]] = [
            lambda s=store: s.start_upload(bad, size=1, content_type="x/y", origin=None),
            lambda s=store: s.stat(bad),
            lambda s=store: s.download_to(bad, io.BytesIO(), generation=1, max_bytes=1),
            lambda s=store: s.promote(bad, _DEST, generation=1),
            lambda s=store: s.promote(_SRC, bad, generation=1),
            lambda s=store: s.discard(bad, generation=1),
            lambda s=store: s.signed_read(bad, filename="a", content_type="x/y"),
        ]
        for op in ops:
            with pytest.raises(ValueError, match="object key"):
                op()
    assert not [r for r in gcs.log if "/o" in r.path]


def test_local_store_refuses_a_symlink_out_of_its_root(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"s")
    root = tmp_path / "root"
    (root / _UPLOADS).mkdir(parents=True)
    (root / _UPLOADS / "link").symlink_to(outside)
    store = _local(root)
    with pytest.raises(ValueError, match="escapes"):
        store.stat("link/secret")
    with pytest.raises(ValueError, match="escapes"):
        store.write_upload("link/new", io.BytesIO(b"x"), max_bytes=9)
    assert sorted(p.name for p in outside.iterdir()) == ["secret"]


def _seed(store: LocalCorpusStore | FakeCorpusStore, data: bytes) -> int:
    store.write_upload(_SRC, io.BytesIO(data), max_bytes=1 << 20)
    found = store.stat(_SRC)
    assert found is not None
    return found.generation


@pytest.mark.parametrize("kind", ["local", "fake"])
def test_offline_stores_behave_like_gcs(tmp_path: Path, kind: str) -> None:
    store = _local(tmp_path) if kind == "local" else FakeCorpusStore()
    assert store.stat(_SRC) is None
    generation = _seed(store, _PDF)
    found = store.stat(_SRC)
    assert found is not None
    assert found.size == len(_PDF)
    assert base64.b64decode(found.crc32c) == google_crc32c.value(_PDF).to_bytes(4, "big")

    # Create-only: an upload key is never written twice.
    with pytest.raises(ExternalServiceError, match="already exists"):
        store.write_upload(_SRC, io.BytesIO(b"other"), max_bytes=99)

    dest = io.BytesIO()
    digest = store.download_to(_SRC, dest, generation=generation, max_bytes=len(_PDF))
    assert (digest, dest.getvalue()) == (hashlib.sha256(_PDF).hexdigest(), _PDF)
    with pytest.raises(CorpusObjectTooLargeError):
        store.download_to(_SRC, io.BytesIO(), generation=generation, max_bytes=len(_PDF) - 1)
    with pytest.raises(StorageObjectNotFoundError):
        store.download_to(_SRC, io.BytesIO(), generation=generation + 1, max_bytes=99)
    with pytest.raises(StorageObjectNotFoundError):
        store.promote(_SRC, _DEST, generation=generation + 1)

    assert store.promote(_SRC, _DEST, generation=generation) is True
    store.discard(_SRC, generation=generation + 1)  # another generation: untouched
    assert store.stat(_SRC) is not None
    store.discard(_SRC, generation=generation)
    store.discard(_SRC, generation=generation)
    assert store.stat(_SRC) is None

    again = _seed(store, b"different")
    assert store.promote(_SRC, _DEST, generation=again) is False
    kept = store.stat(_DEST, area="corpus")
    assert kept is not None
    assert kept.size == len(_PDF)
    store.discard(_DEST, generation=kept.generation)
    assert store.stat(_DEST, area="corpus") == kept


def test_local_upload_is_bounded_and_leaves_nothing_behind(tmp_path: Path) -> None:
    store = _local(tmp_path)
    with pytest.raises(CorpusObjectTooLargeError):
        store.write_upload(_SRC, io.BytesIO(b"x" * 200_000), max_bytes=100_000)
    assert store.stat(_SRC) is None
    assert [p for p in tmp_path.rglob("*") if p.is_file()] == []


def test_local_start_upload_and_signed_read(tmp_path: Path) -> None:
    store = _local(tmp_path)
    url = store.start_upload(_SRC, size=3, content_type="application/pdf", origin=None)
    assert url == f"/api/admin/reference/corpus_files/uploads/{_SRC}/content"
    store.promote(_SRC, _DEST, generation=_seed(store, _PDF))
    link = store.signed_read(_DEST, filename="a.pdf", content_type="application/pdf")
    assert link.startswith("data:application/octet-stream;base64,")


def test_stores_satisfy_the_protocol(gcs: _FakeGcs, tmp_path: Path) -> None:
    stores: list[CorpusStore] = [_gcs_store(gcs), _local(tmp_path), FakeCorpusStore()]
    assert len(stores) == 3


def test_bucket_settings_defaults_and_empty_are_checked() -> None:
    settings = StorageSettings()
    assert settings.corpus_bucket == "lemely-corpus"
    assert settings.corpus_uploads_bucket == "lemely-corpus-uploads"
    for name in ("corpus_bucket", "corpus_uploads_bucket"):
        with pytest.raises(ValueError, match="at least 1 character"):
            StorageSettings.model_validate({name: ""})


# ---------------------------------------------------------------------------
# lemely doctor: corpus_storage
# ---------------------------------------------------------------------------


def _doctor_settings(tmp_path: Path, **storage: object) -> Any:
    from lemely.runtime.config import Settings

    base = Settings()
    update: dict[str, object] = {
        "backend": "gcs",
        "corpus_bucket": _CORPUS,
        "corpus_uploads_bucket": _UPLOADS,
        "gcs_project_number": _NUMBER,
    }
    update.update(storage)
    return base.model_copy(
        update={
            "storage": base.storage.model_copy(update=update),
            "paths": base.paths.model_copy(update={"output_dir": tmp_path}),
        }
    )


def _client_must_not_be_built(*_: object, **__: object) -> None:
    raise AssertionError("this doctor check must not construct a storage client")


def test_doctor_corpus_check_local_reports_both_writable_directories(tmp_path: Path) -> None:
    from lemely.io.storage import check_corpus_storage

    ok, detail = check_corpus_storage(_doctor_settings(tmp_path, backend="local"), no_network=False)
    assert ok, detail
    assert detail == f"{tmp_path / 'storage' / _CORPUS} + {tmp_path / 'storage' / _UPLOADS}"
    assert (tmp_path / "storage" / _CORPUS).is_dir()
    assert (tmp_path / "storage" / _UPLOADS).is_dir()


@pytest.mark.parametrize("backend", ["local", "gcs"])
@pytest.mark.parametrize(
    "storage",
    [
        {"corpus_uploads_bucket": _CORPUS},
        {"corpus_uploads_bucket": f" {_CORPUS.upper()} "},
        {"avatar_bucket": _CORPUS},
        {"tutor_evidence_bucket": _UPLOADS},
        {"bucket": _UPLOADS},
    ],
)
@pytest.mark.parametrize("no_network", [True, False])
def test_doctor_corpus_check_refuses_shared_buckets_offline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backend: str,
    storage: dict[str, str],
    no_network: bool,
) -> None:
    from lemely.io.storage import check_corpus_storage

    monkeypatch.setattr("google.cloud.storage.Client", _client_must_not_be_built)
    settings = _doctor_settings(tmp_path, backend=backend, **storage)
    ok, detail = check_corpus_storage(settings, no_network=no_network)
    assert not ok
    assert "different buckets" in detail
    assert not (tmp_path / "storage").exists()


@pytest.mark.parametrize("no_network", [True, False])
@pytest.mark.parametrize(
    ("storage", "said"),
    [
        ({"corpus_bucket": StorageSettings().corpus_bucket}, "LEMELY_STORAGE__CORPUS_BUCKET"),
        (
            {"corpus_uploads_bucket": StorageSettings().corpus_uploads_bucket},
            "LEMELY_STORAGE__CORPUS_UPLOADS_BUCKET",
        ),
        ({"gcs_project_number": None}, "LEMELY_STORAGE__GCS_PROJECT_NUMBER"),
    ],
)
def test_doctor_corpus_check_fails_placeholders_and_no_number_offline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    storage: dict[str, object],
    said: str,
    no_network: bool,
) -> None:
    from lemely.io.storage import check_corpus_storage

    monkeypatch.setattr("google.cloud.storage.Client", _client_must_not_be_built)
    ok, detail = check_corpus_storage(_doctor_settings(tmp_path, **storage), no_network=no_network)
    assert not ok
    assert said in detail


def test_doctor_corpus_check_does_not_probe_with_no_network(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from lemely.io.storage import check_corpus_storage

    monkeypatch.setattr("google.cloud.storage.Client", _client_must_not_be_built)
    ok, detail = check_corpus_storage(_doctor_settings(tmp_path), no_network=True)
    assert ok, detail
    assert _CORPUS in detail and _UPLOADS in detail
    assert "not probed: --no-network" in detail


@pytest.mark.parametrize(
    ("broken", "said"),
    [
        (None, None),
        (_private_bucket("inherited"), "public access prevention"),
        (_private_bucket(uniform=False), "uniform bucket-level access"),
        (_private_bucket(owner=987654321098), "belongs to project number 987654321098"),
    ],
)
@pytest.mark.parametrize("which", [_CORPUS, _UPLOADS])
def test_doctor_corpus_check_runs_both_first_use_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    gcs: _FakeGcs,
    broken: dict[str, Any] | None,
    said: str | None,
    which: str,
) -> None:
    """The decision the first corpus operation on each bucket would get, read-only."""
    from lemely.io.storage import check_corpus_storage

    client = storage.Client(project="proj-1234", credentials=AnonymousCredentials(), _http=gcs)
    monkeypatch.setattr("google.cloud.storage.Client", lambda *_, **__: client)
    if broken is not None:
        gcs.buckets[which] = broken
    ok, detail = check_corpus_storage(_doctor_settings(tmp_path), no_network=False)
    read = sorted(r.path.rsplit("/", 1)[1] for r in gcs.log)
    assert all(r.method == "GET" for r in gcs.log)
    if said is None:
        assert ok, detail
        assert detail == f"gcs://{_CORPUS} + gcs://{_UPLOADS} (private; owned by project {_NUMBER})"
        assert read == sorted([_CORPUS, _UPLOADS])
    else:
        assert not ok
        assert which in detail and said in detail


def test_doctor_records_corpus_storage_as_advisory(tmp_path: Path) -> None:
    """A bad corpus bucket shows on its own doctor line and never fails the command."""
    from unittest.mock import patch

    from click.testing import CliRunner

    from lemely.app.cli import cli

    (tmp_path / "Sources").mkdir()
    (tmp_path / "outputs").mkdir()
    env = {
        "GEMINI_API_KEY": "test-key-not-validated-with-no-network",
        "ANTHROPIC_API_KEY": "test-anthropic-key-not-validated",
        "LEMELY_PATHS__SOURCES_DIR": str(tmp_path / "Sources"),
        "LEMELY_PATHS__OUTPUT_DIR": str(tmp_path / "outputs"),
        "LEMELY_PATHS__CACHE_DIR": str(tmp_path / "cache"),
        "LEMELY_STORAGE__BACKEND": "gcs",
        "LEMELY_STORAGE__GCS_PROJECT_NUMBER": str(_NUMBER),
        "LEMELY_STORAGE__CORPUS_UPLOADS_BUCKET": _UPLOADS,
    }
    with (
        patch("google.auth.default", return_value=(None, "proj-1234")),
        patch("lemely.io.gemini.GeminiClient.check_reachable", return_value=None),
    ):
        result = CliRunner().invoke(cli, ["--json", "doctor", "--no-network"], env=env)
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    (check,) = [c for c in payload["checks"] if c["name"] == "corpus_storage"]
    assert check["ok"] is False
    assert "LEMELY_STORAGE__CORPUS_BUCKET" in check["detail"]
    assert payload["all_passed"] is True


# ---------------------------------------------------------------------------
# list_objects: read-only, one corpus page at a time
# ---------------------------------------------------------------------------


def test_gcs_listing_pages_the_corpus_bucket_with_reads_only(gcs: _FakeGcs) -> None:
    names = [f"sha256/aa/{i:04d}" for i in range(CORPUS_LIST_PAGE + 2)]
    for name in names:
        gcs.put(_CORPUS, name, b"abc")
    gcs.put(_UPLOADS, _SRC, _PDF)
    store = _gcs_store(gcs)

    first = store.list_objects()
    second = store.list_objects(first.next_token)

    assert [o.path for o in first.objects + second.objects] == names
    assert first.next_token == names[CORPUS_LIST_PAGE - 1] and second.next_token is None
    assert first.objects[0].size == 3
    assert first.objects[0].created == datetime(2026, 10, 1, 8, 30, tzinfo=UTC)
    lists = [r for r in gcs.log if r.path.endswith(f"/b/{_CORPUS}/o")]
    assert [r.query["maxResults"] for r in lists] == [str(CORPUS_LIST_PAGE)] * 2
    assert all(r.method == "GET" for r in gcs.log)
    assert not [r for r in gcs.log if r.path.endswith(f"/b/{_UPLOADS}/o")]


def test_local_listing_pages_by_name_and_skips_partial_writes(tmp_path: Path) -> None:
    store = LocalCorpusStore(tmp_path, corpus_bucket=_CORPUS, uploads_bucket=_UPLOADS)
    root = tmp_path / _CORPUS
    names = [f"sha256/ab/{i:04d}" for i in range(CORPUS_LIST_PAGE + 1)]
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(b"xy")
    (root / "sha256/ab/.partial-1").write_bytes(b"half")
    (tmp_path / _UPLOADS).mkdir()
    (tmp_path / _UPLOADS / _SRC).write_bytes(_PDF)

    first = store.list_objects()
    second = store.list_objects(first.next_token)

    assert [o.path for o in first.objects + second.objects] == names
    assert len(first.objects) == CORPUS_LIST_PAGE and second.next_token is None
    assert first.objects[0].size == 2 and first.objects[0].created.tzinfo is not None


def test_fake_listing_matches_the_page_size() -> None:
    fake = FakeCorpusStore()
    for i in range(CORPUS_LIST_PAGE + 1):
        fake.objects[("corpus", f"sha256/ab/{i:04d}")] = (1, b"z")
    fake.objects[("uploads", _SRC)] = (1, _PDF)
    first = fake.list_objects()
    assert len(first.objects) == CORPUS_LIST_PAGE
    (rest,) = fake.list_objects(first.next_token).objects
    assert rest.path == f"sha256/ab/{CORPUS_LIST_PAGE:04d}"
