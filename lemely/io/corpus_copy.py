"""Fetch one corpus file from staging's bucket by a copy link the browser carries.

Production must not trust the link (releases Review Focus 3). :func:`check_copy_url`
accepts only a bare V4 signed GET of ``/<staging corpus bucket>/sha256/<aa>/<sha256>``
on ``storage.googleapis.com``, judged on the raw string rather than a lenient parser's
reading of it. :func:`download_copy` then makes exactly that one request: no
redirects, no proxies or netrc from the environment, no decoding, no byte past the
declared size and no body read past the deadline. The caller still owns ``dest``: on
any error it may hold a partial file, which the caller discards.

A copy link is a credential. It is never logged (httpx logs full URLs at INFO, so its
loggers are silenced for the call), never put in an error message, and never chained
into a traceback.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from contextlib import contextmanager
from typing import TYPE_CHECKING, BinaryIO, Final

import httpx

from lemely.io.storage import CORPUS_COPY_SECONDS
from lemely.runtime.errors import ExternalServiceError, LemelyError

if TYPE_CHECKING:
    from collections.abc import Iterator

_HOST: Final = "storage.googleapis.com"
_ORIGINS: Final = (f"https://{_HOST}/", f"https://{_HOST}:443/")
_QUERY_NAMES: Final = frozenset(
    {
        "X-Goog-Algorithm",
        "X-Goog-Credential",
        "X-Goog-Date",
        "X-Goog-Expires",
        "X-Goog-SignedHeaders",
        "X-Goog-Signature",
    }
)
_SHA256: Final = re.compile(r"[0-9a-f]{64}")
_BUCKET: Final = re.compile(r"[a-z0-9][a-z0-9._-]{1,220}[a-z0-9]")
# Printable ASCII without space, backslash or '#': nothing a parser could drop or reinterpret.
_URL_CHARS: Final = re.compile(r"[!-~]+")
_QUERY_VALUE: Final = re.compile(r"(?:[A-Za-z0-9._~-]|%[0-9A-F]{2})+")
_EXPIRES: Final = re.compile(r"[1-9][0-9]{0,2}")
# ASCII only: str.isdigit() and int() also take U+00B2 (int() raises) and U+0661 (reads as 1).
_LENGTH: Final = re.compile(r"[0-9]{1,20}")
_MAX_URL: Final = 4096
#: Per connect, write or read (httpx timeouts are per operation). A server that stalls
#: is cut this long after its last byte; one that drips is cut at the deadline.
_STEP_SECONDS: Final = 10.0
COPY_DEADLINE_SECONDS: Final = 45.0
#: What a caller (a release transfer) budgets for one :func:`download_copy` with the
#: default deadline. The deadline is checked only between body chunks: TCP connect,
#: TLS handshake, sending and the response headers are each bounded by a step, and the
#: read in flight when the deadline passes may take one more. That is at most
#: max(45, 4 x 10) + 10 = 55 s; this keeps 20 s of margin. Not covered: DNS resolution
#: (the system resolver's own timeout) and a server dripping header bytes under a step
#: apart, which the pinned host (Google) makes moot.
COPY_WORST_CASE_SECONDS: Final = COPY_DEADLINE_SECONDS + 3 * _STEP_SECONDS
_QUIET_LOGGERS: Final = ("httpx", "httpcore")


class LinkRefused(LemelyError):
    """The copy link is not a bare signed GET of the pinned bucket's object for that hash."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Copy link refused: {reason}.")
        self.reason = reason


class FileRejected(LemelyError):
    """Staging answered, but not with exactly the declared bytes. Retrying cannot help."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Staging file rejected: {reason}.")
        self.reason = reason


class CopyFailed(ExternalServiceError):
    """Staging could not be reached in time, or was busy. Retrying with a new link may help."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"Staging file could not be copied: {reason}.")
        self.reason = reason


def _checked(url: str, *, bucket: str | None, sha256: str) -> httpx.URL:
    """The one URL this link may be, or :class:`LinkRefused`."""
    if not bucket:
        raise LinkRefused("no source bucket is configured")
    if _BUCKET.fullmatch(bucket) is None:
        raise LinkRefused("the source bucket name is invalid")
    if _SHA256.fullmatch(sha256) is None:
        raise LinkRefused("not a SHA-256")
    if len(url) > _MAX_URL or _URL_CHARS.fullmatch(url) is None or "\\" in url or "#" in url:
        raise LinkRefused("unexpected characters")
    origin = next((o for o in _ORIGINS if url.startswith(o)), None)
    if origin is None:
        raise LinkRefused("not https://storage.googleapis.com")
    path, _, query = url[len(origin) - 1 :].partition("?")
    if path != f"/{bucket}/sha256/{sha256[:2]}/{sha256}":
        raise LinkRefused("not that file in the source bucket")
    params: dict[str, str] = {}
    for part in query.split("&"):
        name, _, value = part.partition("=")
        if name in params or _QUERY_VALUE.fullmatch(value) is None:
            raise LinkRefused("unexpected query")
        params[name] = value
    if params.keys() != _QUERY_NAMES:
        raise LinkRefused("unexpected query")
    if params["X-Goog-Algorithm"] != "GOOG4-RSA-SHA256" or params["X-Goog-SignedHeaders"] != "host":
        raise LinkRefused("not a bare V4 signature")
    expires = params["X-Goog-Expires"]
    if _EXPIRES.fullmatch(expires) is None or int(expires) > CORPUS_COPY_SECONDS:
        raise LinkRefused("lives too long")
    # What httpx will send must be what was judged, byte for byte.
    target = httpx.URL(url)
    sent = (target.scheme, target.host, target.port, target.userinfo, target.raw_path)
    if sent != ("https", _HOST, None, b"", f"{path}?{query}".encode("ascii")):
        raise LinkRefused("ambiguous")
    return target


def check_copy_url(url: str, *, bucket: str | None, sha256: str) -> None:
    """Raise :class:`LinkRefused` unless ``url`` is a copy link for exactly this file.

    ``bucket`` is ``settings.storage.release_source_bucket``; ``None`` refuses all.
    Scheme ``https``, host exactly ``storage.googleapis.com``, port absent or 443, no
    userinfo or fragment, raw path exactly ``/<bucket>/sha256/<aa>/<sha256>`` (so any
    ``%``, ``//`` or dot segment fails), and a query of exactly the six V4 names,
    each once, signing only ``host`` and living at most 900 s.
    """
    _checked(url, bucket=bucket, sha256=sha256)


_quiet_lock = threading.Lock()
_quiet_users = 0
_saved_levels: dict[str, int] = {}


@contextmanager
def _quiet_http_logs() -> Iterator[None]:
    """Silence httpx and httpcore (and any configured child) while any copy runs."""
    global _quiet_users
    with _quiet_lock:
        if _quiet_users == 0:
            names = [
                name
                for name in logging.root.manager.loggerDict
                if any(name == q or name.startswith(f"{q}.") for q in _QUIET_LOGGERS)
            ]
            for name in {*names, *_QUIET_LOGGERS}:
                logger = logging.getLogger(name)
                _saved_levels[name] = logger.level
                logger.setLevel(logging.CRITICAL + 1)
        _quiet_users += 1
    try:
        yield
    finally:
        with _quiet_lock:
            _quiet_users -= 1
            if _quiet_users == 0:
                for name, level in _saved_levels.items():
                    logging.getLogger(name).setLevel(level)
                _saved_levels.clear()


def _require_answer(response: httpx.Response, size: int) -> None:
    status = response.status_code
    if status >= 500 or status in (408, 429):
        raise CopyFailed("staging storage is busy")
    if status in (401, 403):  # the link expired or a clock drifted: a new link may work
        raise CopyFailed("the link was not accepted")
    if status != 200:
        raise FileRejected(f"status {status}")
    if "content-encoding" in response.headers:
        raise FileRejected("encoded")
    lengths = response.headers.get_list("content-length")
    if len(lengths) != 1 or _LENGTH.fullmatch(lengths[0]) is None or int(lengths[0]) != size:
        raise FileRejected("not the declared size")


def _copy_body(
    response: httpx.Response, dest: BinaryIO, *, size: int, sha256: str, stop: float
) -> None:
    digest = hashlib.sha256()
    count = 0
    for chunk in response.iter_raw():
        count += len(chunk)
        if count > size:
            raise FileRejected("larger than declared")
        if time.monotonic() > stop:
            raise CopyFailed("too slow")
        digest.update(chunk)
        dest.write(chunk)
    if count != size:
        raise FileRejected("shorter than declared")
    if digest.hexdigest() != sha256:
        raise FileRejected("hash mismatch")


def download_copy(
    url: str,
    dest: BinaryIO,
    *,
    bucket: str | None,
    sha256: str,
    size: int,
    deadline_seconds: float = COPY_DEADLINE_SECONDS,
    _transport: httpx.BaseTransport | None = None,
) -> None:
    """Write exactly the ``size`` bytes hashing to ``sha256`` from ``url`` into ``dest``.

    Checks the link first (:class:`LinkRefused`). Then one GET: status exactly 200, no
    ``Content-Encoding``, ``Content-Length`` equal to ``size``, raw bytes counted and
    hashed as they stream, refused one chunk past ``size`` (:class:`FileRejected`).
    Unreachable, busy (5xx, 408, 429), link not accepted (401, 403: expired or clock
    skew) or still reading the body ``deadline_seconds`` after the call began:
    :class:`CopyFailed`. The deadline is checked between body chunks only; connecting,
    sending and the headers are each bounded by a 10 s step instead, so the call can
    outlast it (budget :data:`COPY_WORST_CASE_SECONDS`).
    ``_transport`` is for tests only.
    """
    target = _checked(url, bucket=bucket, sha256=sha256)
    if size < 0:
        raise ValueError("size must not be negative")
    stop = time.monotonic() + deadline_seconds
    with _quiet_http_logs():
        try:
            with (
                httpx.Client(
                    transport=_transport,
                    follow_redirects=False,
                    trust_env=False,
                    timeout=httpx.Timeout(min(_STEP_SECONDS, deadline_seconds)),
                    headers={"Accept-Encoding": "identity"},
                ) as client,
                client.stream("GET", target) as response,
            ):
                _require_answer(response, size)
                _copy_body(response, dest, size=size, sha256=sha256, stop=stop)
        except httpx.HTTPError:
            # Not chained: httpx errors carry the request, and so the link.
            raise CopyFailed("staging storage could not be reached") from None


__all__ = [
    "COPY_DEADLINE_SECONDS",
    "COPY_WORST_CASE_SECONDS",
    "CopyFailed",
    "FileRejected",
    "LinkRefused",
    "check_copy_url",
    "download_copy",
]
