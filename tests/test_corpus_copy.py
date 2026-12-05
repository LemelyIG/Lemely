"""Copy links and the download guard (releases Task 4, Review Focus 3).

Production downloads a corpus file from a URL the browser hands it. These tests pin
that it connects only to the staging corpus bucket's object for one exact hash,
follows nothing, never decodes, stops at the declared size and the deadline, and
never logs the link. Every request goes to an ``httpx.MockTransport`` or the fake
GCS session from ``tests/test_corpus_storage.py``: nothing reaches the network.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import logging
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import pytest
from google.cloud import storage

from lemely.io import corpus_copy
from lemely.io.corpus_copy import (
    CopyFailed,
    FileRejected,
    LinkRefused,
    check_copy_url,
    download_copy,
)
from lemely.io.storage import CORPUS_COPY_SECONDS, build_corpus_store
from lemely.io.storage_gcs import GcsCorpusStore
from lemely.io.storage_local import LocalCorpusStore
from lemely.runtime.config import Settings
from lemely.runtime.errors import ExternalServiceError
from tests.storage_fakes import FakeCorpusStore
from tests.test_corpus_storage import (
    _CORPUS,
    _NUMBER,
    _UPLOADS,
    _FakeGcs,
    _gcs_store,
)
from tests.test_storage_gcs import _real_service_account_credentials

DATA = b"%PDF-1.7 a staging corpus file\n" * 40
SHA = hashlib.sha256(DATA).hexdigest()
OTHER_SHA = hashlib.sha256(b"another file").hexdigest()
BUCKET = "proj-1234-corpus-staging"
SIGNATURE = "5e1f" * 64  # what must never be logged
HOST = "storage.googleapis.com"


def _key(sha: str = SHA) -> str:
    return f"sha256/{sha[:2]}/{sha}"


def _params(**changes: str | None) -> list[tuple[str, str]]:
    params = {
        "X-Goog-Algorithm": "GOOG4-RSA-SHA256",
        "X-Goog-Credential": quote(
            "sa@proj-1234.iam.gserviceaccount.com/20261203/auto/storage/goog4_request", safe=""
        ),
        "X-Goog-Date": "20261203T101500Z",
        "X-Goog-Expires": "900",
        "X-Goog-SignedHeaders": "host",
        "X-Goog-Signature": SIGNATURE,
    }
    for name, value in changes.items():
        if value is None:
            params.pop(name.replace("_", "-"), None)
        else:
            params[name.replace("_", "-")] = value
    return list(params.items())


def _url(
    *,
    prefix: str = f"https://{HOST}",
    path: str | None = None,
    params: list[tuple[str, str]] | None = None,
    suffix: str = "",
) -> str:
    query = "&".join(f"{k}={v}" for k, v in (params if params is not None else _params()))
    return f"{prefix}{path if path is not None else f'/{BUCKET}/{_key()}'}?{query}{suffix}"


GOOD = _url()


# ---------------------------------------------------------------------------
# check_copy_url
# ---------------------------------------------------------------------------


def test_a_real_link_shape_passes() -> None:
    check_copy_url(GOOD, bucket=BUCKET, sha256=SHA)
    check_copy_url(_url(prefix=f"https://{HOST}:443"), bucket=BUCKET, sha256=SHA)


REFUSED: dict[str, tuple[str, str | None, str]] = {
    # name: (url, bucket, sha256)
    "http": (_url(prefix=f"http://{HOST}"), BUCKET, SHA),
    "suffix host": (_url(prefix=f"https://{HOST}.evil.com"), BUCKET, SHA),
    "userinfo": (_url(prefix=f"https://evil@{HOST}"), BUCKET, SHA),
    "userinfo trick": (_url(prefix=f"https://{HOST}@evil.com"), BUCKET, SHA),
    "port 8443": (_url(prefix=f"https://{HOST}:8443"), BUCKET, SHA),
    "empty port": (_url(prefix=f"https://{HOST}:"), BUCKET, SHA),
    "upper host": (_url(prefix="https://STORAGE.googleapis.com"), BUCKET, SHA),
    "metadata ip": (_url(prefix="https://169.254.169.254"), BUCKET, SHA),
    "ipv6 loopback": (_url(prefix="https://[::1]"), BUCKET, SHA),
    "another bucket": (_url(path=f"/proj-1234-corpus-production/{_key()}"), BUCKET, SHA),
    "another hash": (_url(path=f"/{BUCKET}/{_key(OTHER_SHA)}"), BUCKET, SHA),
    "encoded slash": (_url(path=f"/{BUCKET}%2Fsha256/{SHA[:2]}/{SHA}"), BUCKET, SHA),
    "encoded char": (_url(path=f"/{BUCKET}/sha256/{SHA[:2]}/%61{SHA[1:]}"), BUCKET, SHA),
    "dot dot": (_url(path=f"/{BUCKET}/sha256/../sha256/{SHA[:2]}/{SHA}"), BUCKET, SHA),
    "dot segment": (_url(path=f"/{BUCKET}/./sha256/{SHA[:2]}/{SHA}"), BUCKET, SHA),
    "double slash": (_url(path=f"/{BUCKET}//sha256/{SHA[:2]}/{SHA}"), BUCKET, SHA),
    "trailing slash": (_url(path=f"/{BUCKET}/{_key()}/"), BUCKET, SHA),
    "fragment": (_url(suffix="#x"), BUCKET, SHA),
    "empty fragment": (_url(suffix="#"), BUCKET, SHA),
    "extra query name": (_url(params=[*_params(), ("alt", "json")]), BUCKET, SHA),
    "duplicate name": (_url(params=[*_params(), ("X-Goog-Expires", "900")]), BUCKET, SHA),
    "missing name": (_url(params=_params(X_Goog_Signature=None)), BUCKET, SHA),
    "lower-case name": (
        _url(params=[(k.lower(), v) for k, v in _params()]),
        BUCKET,
        SHA,
    ),
    "expires 901": (_url(params=_params(X_Goog_Expires="901")), BUCKET, SHA),
    "expires 0": (_url(params=_params(X_Goog_Expires="0")), BUCKET, SHA),
    "expires not a number": (_url(params=_params(X_Goog_Expires="9e2")), BUCKET, SHA),
    "expires padded": (_url(params=_params(X_Goog_Expires="0900")), BUCKET, SHA),
    "more signed headers": (
        _url(params=_params(X_Goog_SignedHeaders="host%3Brange")),
        BUCKET,
        SHA,
    ),
    "other algorithm": (_url(params=_params(X_Goog_Algorithm="GOOG4-HMAC-SHA256")), BUCKET, SHA),
    "value with space": (_url(params=_params(X_Goog_Date="2026 12")), BUCKET, SHA),
    "value with markup": (_url(params=_params(X_Goog_Signature="ab<cd")), BUCKET, SHA),
    "half escape": (_url(params=_params(X_Goog_Credential="sa%4")), BUCKET, SHA),
    "empty value": (_url(params=_params(X_Goog_Signature="")), BUCKET, SHA),
    "empty query part": (GOOD + "&", BUCKET, SHA),
    "no query": (GOOD.split("?")[0], BUCKET, SHA),
    "tab in host": (GOOD.replace(HOST, "storage.googleapis.com\t.evil.com"), BUCKET, SHA),
    "newline": (GOOD.replace("/sha256/", "/sha256/\n"), BUCKET, SHA),
    "backslash": (GOOD.replace(f"/{BUCKET}/", f"\\{BUCKET}/"), BUCKET, SHA),
    "non-ascii": (GOOD.replace("sha256/", "sh\u0430256/"), BUCKET, SHA),
    "unset bucket": (GOOD, None, SHA),
    "blank bucket": (GOOD, "", SHA),
    "not a hash": (
        _url(path=f"/{BUCKET}/sha256/{SHA[:2].upper()}/{SHA.upper()}"),
        BUCKET,
        SHA.upper(),
    ),
    "short hash": (_url(path=f"/{BUCKET}/sha256/ab/ab"), BUCKET, "ab"),
}


@pytest.mark.parametrize("case", sorted(REFUSED))
def test_refused(case: str) -> None:
    url, bucket, sha = REFUSED[case]
    with pytest.raises(LinkRefused) as caught:
        check_copy_url(url, bucket=bucket, sha256=sha)
    assert SIGNATURE not in str(caught.value)
    assert caught.value.__cause__ is None


# ---------------------------------------------------------------------------
# download_copy
# ---------------------------------------------------------------------------


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Body(httpx.SyncByteStream):
    """A response body served in pieces, optionally advancing a clock before each."""

    def __init__(self, data: bytes, *, piece: int = 64, clock: _Clock | None = None) -> None:
        self.data, self.piece, self.clock = data, piece, clock
        self.served = 0

    def __iter__(self) -> Iterator[bytes]:
        for start in range(0, len(self.data), self.piece):
            if self.clock is not None:
                self.clock.now += 10
            self.served += 1
            yield self.data[start : start + self.piece]


def _ok(body: bytes = DATA, /, **headers: str) -> httpx.Response:
    sent = {"Content-Length": str(len(body)), "Content-Type": "application/pdf", **headers}
    return httpx.Response(200, headers=sent, stream=_Body(body))


class _Server:
    """Answers storage.googleapis.com with ``answer``; any other host is recorded as a breach."""

    def __init__(self, answer: Callable[[httpx.Request], httpx.Response]) -> None:
        self.answer = answer
        self.requests: list[httpx.Request] = []
        self.elsewhere: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host != HOST:
            self.elsewhere.append(request)
            return _ok()
        self.requests.append(request)
        return self.answer(request)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


def _download(server: _Server, *, size: int = len(DATA), sha: str = SHA, url: str = GOOD) -> bytes:
    sink = io.BytesIO()
    download_copy(url, sink, bucket=BUCKET, sha256=sha, size=size, _transport=server.transport)
    return sink.getvalue()


def test_downloads_exactly_the_verified_bytes() -> None:
    server = _Server(lambda r: _ok())
    assert _download(server) == DATA
    (request,) = server.requests
    assert str(request.url) == GOOD
    assert request.method == "GET"
    assert request.headers["accept-encoding"] == "identity"
    assert "authorization" not in request.headers
    assert "cookie" not in request.headers
    timeout = request.extensions["timeout"]
    assert all(value is not None and 0 < value <= 10 for value in timeout.values())


def test_a_bad_link_is_refused_before_any_request() -> None:
    server = _Server(lambda r: _ok())
    with pytest.raises(LinkRefused):
        _download(server, url=_url(path=f"/{BUCKET}/{_key(OTHER_SHA)}"))
    with pytest.raises(LinkRefused):
        _download(server, url=_url(prefix="https://169.254.169.254"))
    assert server.requests == server.elsewhere == []


def test_redirect_is_not_followed() -> None:
    def redirect(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example/steal"})

    server = _Server(redirect)
    with pytest.raises(FileRejected):
        _download(server)
    assert len(server.requests) == 1
    assert server.elsewhere == []


def test_the_client_trusts_nothing_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Proxies, netrc and redirects are client settings; a given transport would mask them."""
    made: list[dict[str, Any]] = []
    real = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        made.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(corpus_copy.httpx, "Client", client)
    assert _download(_Server(lambda r: _ok())) == DATA
    (kwargs,) = made
    assert kwargs["trust_env"] is False
    assert kwargs["follow_redirects"] is False
    assert "auth" not in kwargs
    assert "cookies" not in kwargs


GZIPPED = gzip.compress(DATA)

REJECTED: dict[str, tuple[Callable[[httpx.Request], httpx.Response], int, str]] = {
    # name: (answer, size, sha256)
    "206": (
        lambda r: httpx.Response(
            206, headers={"Content-Length": str(len(DATA))}, stream=_Body(DATA)
        ),
        len(DATA),
        SHA,
    ),
    "204": (lambda r: httpx.Response(204), len(DATA), SHA),
    "404": (lambda r: httpx.Response(404, content=b"no such object"), len(DATA), SHA),
    "wrong length header": (
        lambda r: _ok(**{"Content-Length": str(len(DATA) - 1)}),
        len(DATA),
        SHA,
    ),
    # Unicode digits a str.isdigit() or int() would take (U+00B2 crashes int(); U+0661 is 1).
    "superscript length": (
        lambda r: httpx.Response(
            200, headers=[(b"Content-Length", b"\xb2")], stream=_Body(DATA[:2])
        ),
        2,
        hashlib.sha256(DATA[:2]).hexdigest(),
    ),
    "arabic-indic length": (
        lambda r: httpx.Response(
            200, headers=[(b"Content-Length", "\u0661".encode())], stream=_Body(DATA[:1])
        ),
        1,
        hashlib.sha256(DATA[:1]).hexdigest(),
    ),
    "no length header": (
        lambda r: httpx.Response(200, stream=_Body(DATA)),
        len(DATA),
        SHA,
    ),
    # The bytes as sent are exactly the declared size and hash: only the encoding refuses them.
    "gzip": (
        lambda r: _ok(GZIPPED, **{"Content-Encoding": "gzip"}),
        len(GZIPPED),
        hashlib.sha256(GZIPPED).hexdigest(),
    ),
    "identity encoding header": (
        lambda r: _ok(**{"Content-Encoding": "identity"}),
        len(DATA),
        SHA,
    ),
    "one byte too many": (
        lambda r: httpx.Response(
            200, headers={"Content-Length": str(len(DATA))}, stream=_Body(DATA + b"!")
        ),
        len(DATA),
        SHA,
    ),
    "one byte short": (
        lambda r: httpx.Response(
            200, headers={"Content-Length": str(len(DATA))}, stream=_Body(DATA[:-1])
        ),
        len(DATA),
        SHA,
    ),
    "right length wrong hash": (lambda r: _ok(DATA[:-1] + b"?"), len(DATA), SHA),
}


# Each refusal names the guard that fired, so one guard cannot hide behind another.
REASONS = {
    "206": "status 206",
    "204": "status 204",
    "404": "status 404",
    "wrong length header": "not the declared size",
    "no length header": "not the declared size",
    "superscript length": "not the declared size",
    "arabic-indic length": "not the declared size",
    "gzip": "encoded",
    "identity encoding header": "encoded",
    "one byte too many": "larger than declared",
    "one byte short": "shorter than declared",
    "right length wrong hash": "hash mismatch",
}


@pytest.mark.parametrize("case", sorted(REJECTED))
def test_rejected(case: str) -> None:
    answer, size, sha = REJECTED[case]
    path = f"/{BUCKET}/{_key(sha)}"
    server = _Server(answer)
    with pytest.raises(FileRejected) as caught:
        _download(server, size=size, sha=sha, url=_url(path=path))
    assert caught.value.reason == REASONS[case]
    assert SIGNATURE not in str(caught.value)
    assert server.elsewhere == []


def test_stops_reading_at_one_byte_past_the_size() -> None:
    body = _Body(DATA * 50, piece=len(DATA))
    server = _Server(
        lambda r: httpx.Response(200, headers={"Content-Length": str(len(DATA))}, stream=body)
    )
    with pytest.raises(FileRejected):
        _download(server)
    assert body.served == 2


def test_slow_drip_past_the_deadline_is_cut(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = _Clock()
    monkeypatch.setattr(corpus_copy.time, "monotonic", clock)
    body = _Body(DATA, piece=len(DATA) // 10, clock=clock)  # 10 s per piece, 45 s allowed
    server = _Server(
        lambda r: httpx.Response(200, headers={"Content-Length": str(len(DATA))}, stream=body)
    )
    with pytest.raises(CopyFailed):
        _download(server)
    assert 4 <= body.served <= 5


@pytest.mark.parametrize("status", [500, 503, 429, 401, 403])
def test_server_trouble_is_retryable(status: int) -> None:
    """Busy storage, and a link that expired or a clock that drifted: retry with a new link."""
    server = _Server(lambda r: httpx.Response(status, content=b"busy"))
    with pytest.raises(CopyFailed):
        _download(server)


def test_connection_failure_is_retryable_and_hides_the_link() -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}", request=request)

    server = _Server(fail)
    with pytest.raises(CopyFailed) as caught:
        _download(server)
    assert isinstance(caught.value, ExternalServiceError)
    assert SIGNATURE not in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


def test_link_is_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    levels = {name: logging.getLogger(name).level for name in ("httpx", "httpcore")}

    # Non-vacuous: httpx logs the whole URL at INFO when nothing silences it.
    with httpx.Client(transport=_Server(lambda r: _ok()).transport) as client:
        client.get(GOOD)
    assert SIGNATURE in caplog.text
    caplog.clear()

    _download(_Server(lambda r: _ok()))
    for answer in (
        lambda r: httpx.Response(302, headers={"Location": "https://e.x/"}),
        lambda r: httpx.Response(503),
    ):
        with pytest.raises((FileRejected, CopyFailed)):
            _download(_Server(answer))
    with pytest.raises(LinkRefused):
        _download(_Server(lambda r: _ok()), url=GOOD.replace(BUCKET, "other-bucket"))

    assert SIGNATURE not in caplog.text
    for record in caplog.records:
        assert SIGNATURE not in record.getMessage()
    assert {name: logging.getLogger(name).level for name in levels} == levels

    # And httpx logs again afterwards: the silence lasted only for the copy.
    with httpx.Client(transport=_Server(lambda r: _ok()).transport) as client:
        client.get(GOOD)
    assert SIGNATURE in caplog.text


# ---------------------------------------------------------------------------
# CorpusStore.signed_copy and put_new
# ---------------------------------------------------------------------------


def _signing_store(gcs: _FakeGcs, *, signs_copies: bool = True) -> GcsCorpusStore:
    client = storage.Client(
        project="proj-1234", credentials=_real_service_account_credentials(), _http=gcs
    )
    return GcsCorpusStore(
        corpus_bucket=_CORPUS,
        uploads_bucket=_UPLOADS,
        project_number=_NUMBER,
        signs_copies=signs_copies,
        _client=client,
    )


def test_signed_copy_is_900s_get_on_the_corpus_bucket() -> None:
    gcs = _FakeGcs()
    url = _signing_store(gcs).signed_copy(_key())

    assert CORPUS_COPY_SECONDS == 900
    # A real V4 signature from a real key passes the production guard as is.
    check_copy_url(url, bucket=_CORPUS, sha256=SHA)
    split = urlsplit(url)
    assert split.path == f"/{_CORPUS}/{_key()}"
    query = parse_qs(split.query)
    assert query["X-Goog-Expires"] == ["900"]
    assert query["X-Goog-SignedHeaders"] == ["host"]
    # Only the corpus bucket was looked at; nothing was written anywhere.
    assert {r.path for r in gcs.log} == {f"/storage/v1/b/{_CORPUS}"}
    assert all(r.method == "GET" for r in gcs.log)


def test_signed_copy_is_refused_outside_staging() -> None:
    with pytest.raises(ExternalServiceError):
        _signing_store(_FakeGcs(), signs_copies=False).signed_copy(_key())


def test_signed_copy_refuses_an_unsafe_key() -> None:
    with pytest.raises(ValueError):
        _signing_store(_FakeGcs()).signed_copy("../sha256/x")


@pytest.mark.parametrize(
    ("environment", "signs"), [("staging", True), ("production", False), (None, False)]
)
def test_only_staging_builds_a_store_that_signs_copies(
    environment: str | None, signs: bool
) -> None:
    settings = Settings.model_validate({"environment": environment, "storage": {"backend": "gcs"}})
    store = build_corpus_store(settings)
    assert isinstance(store, GcsCorpusStore)
    assert store.signs_copies is signs


def test_local_and_fake_stores_have_no_copy_links(tmp_path: Any) -> None:
    local = LocalCorpusStore(tmp_path, corpus_bucket="c", uploads_bucket="u")
    with pytest.raises(ExternalServiceError):
        local.signed_copy(_key())
    fake = FakeCorpusStore()
    check_copy_url(fake.signed_copy(_key()), bucket=fake.corpus_bucket, sha256=SHA)


def test_put_new_creates_in_the_uploads_bucket_only() -> None:
    gcs = _FakeGcs()
    stat = _gcs_store(gcs).put_new(
        "release/t1/" + SHA, io.BytesIO(DATA), size=len(DATA), content_type="application/pdf"
    )
    stored = gcs.objects[(_UPLOADS, "release/t1/" + SHA)]
    assert stored.data == DATA
    assert (stat.generation, stat.size) == (55, len(DATA))
    assert (_CORPUS, "release/t1/" + SHA) not in gcs.objects


def test_put_new_never_overwrites(tmp_path: Any) -> None:
    gcs = _FakeGcs()
    gcs.put(_UPLOADS, "release/t1/x", b"first", generation=9)
    with pytest.raises(ExternalServiceError):
        _gcs_store(gcs).put_new(
            "release/t1/x", io.BytesIO(DATA), size=len(DATA), content_type="application/pdf"
        )
    assert gcs.objects[(_UPLOADS, "release/t1/x")].data == b"first"

    for store in (
        LocalCorpusStore(tmp_path, corpus_bucket="c", uploads_bucket="u"),
        FakeCorpusStore(),
    ):
        store.put_new("release/t1/x", io.BytesIO(b"first"), size=5, content_type="application/pdf")
        with pytest.raises(ExternalServiceError):
            store.put_new("release/t1/x", io.BytesIO(DATA), size=len(DATA), content_type="x/y")
        stat = store.stat("release/t1/x")
        assert stat is not None
        assert stat.size == 5


@pytest.mark.parametrize("source", [DATA, DATA[:2]], ids=["longer", "shorter"])
def test_put_new_refuses_a_source_not_the_declared_size(tmp_path: Any, source: bytes) -> None:
    from lemely.io.storage import CorpusObjectTooLargeError

    for store in (
        LocalCorpusStore(tmp_path, corpus_bucket="c", uploads_bucket="u"),
        FakeCorpusStore(),
    ):
        with pytest.raises(CorpusObjectTooLargeError):
            store.put_new("release/t1/y", io.BytesIO(source), size=3, content_type="x/y")
        assert store.stat("release/t1/y") is None


def test_gcs_put_new_discards_what_it_made_from_a_longer_source() -> None:
    from lemely.io.storage import CorpusObjectTooLargeError

    gcs = _FakeGcs()
    with pytest.raises(CorpusObjectTooLargeError):
        _gcs_store(gcs).put_new("release/t1/y", io.BytesIO(DATA), size=3, content_type="x/y")
    assert (_UPLOADS, "release/t1/y") not in gcs.objects
    (delete,) = [r for r in gcs.log if r.method == "DELETE"]
    assert f"/b/{_UPLOADS}/o/" in delete.path
    assert delete.query["generation"] == delete.query["ifGenerationMatch"] == "55"


def test_gcs_put_new_discards_an_object_gcs_stored_at_another_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lemely.io.storage import CorpusObjectTooLargeError

    gcs = _FakeGcs()
    put = gcs.put
    monkeypatch.setattr(
        gcs, "put", lambda b, n, data, generation=11: put(b, n, data[:-1], generation)
    )
    with pytest.raises(CorpusObjectTooLargeError):
        _gcs_store(gcs).put_new(
            "release/t1/y", io.BytesIO(DATA), size=len(DATA), content_type="x/y"
        )
    assert (_UPLOADS, "release/t1/y") not in gcs.objects


def test_gcs_put_new_creates_nothing_from_a_shorter_source() -> None:
    from lemely.io.storage import CorpusObjectTooLargeError

    gcs = _FakeGcs()
    with pytest.raises(CorpusObjectTooLargeError):
        _gcs_store(gcs).put_new("release/t1/y", io.BytesIO(DATA[:2]), size=3, content_type="x/y")
    assert (_UPLOADS, "release/t1/y") not in gcs.objects
    assert not [r for r in gcs.log if r.method != "GET"]
