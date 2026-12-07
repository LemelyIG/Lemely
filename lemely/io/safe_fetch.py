"""The automations' one way out to the internet.

Every automation fetch goes through :class:`SafeFetch`, because a job fetches
URLs it built from what an earlier page said, which makes it a server-side
request forgery surface. The rules, each enforced here and nowhere else:

* ``https`` to one of :data:`ALLOWED_HOSTS` exactly, with no port, no userinfo
  and nothing else in the authority. The raw text and httpx's parse must
  agree on the host, and the request uses the URL as httpx parsed it, so the
  check and the connection cannot read the URL differently.
* The host is looked up here, and every address it resolves to must be public
  (:attr:`ipaddress.IPv4Address.is_global`), or nothing is sent. The request
  then connects to those addresses, IPv4 first (Cloud Run has no IPv6 egress
  by default), sending the host name as ``Host`` and as the TLS server name
  (certificates are checked against it). So the address checked is the
  address used: a second lookup cannot answer differently.
* The next address is tried only when connecting failed (refused,
  unreachable, connect timeout). A TLS or certificate failure is
  ``FetchFailed("tls")`` and stops there; once the connection is up, any
  failure stops there too, so a request is never sent twice.
* Redirects are never followed: a redirect could point anywhere.
* No proxy, ``.netrc`` or other environment settings (``trust_env=False``);
  certificates are verified (httpx's default, never overridden); no cookie is
  stored or sent.
* The body is counted after decoding. A gzip body is decompressed here, at
  most ``max_bytes + 1`` bytes at a time, so a small compressed body cannot
  expand in memory; a truncated stream, trailing bytes or a second member is
  refused. Any other content encoding is refused.
* The whole fetch -- lookup, connect, headers and body, slow servers included -- takes
  at most ``total_timeout`` of wall-clock time, and each phase at most 5 s.
  The bound is a cancellation (``anyio.fail_after``), not a check between
  reads, so a server dribbling header bytes cannot hold a request open.
* Requests to one host start at least ``spacing`` seconds apart.

Each call runs its own event loop (``anyio.run``) with a fresh client, so call
it from synchronous code (a job step or worker thread), never from a coroutine.
"""

from __future__ import annotations

import functools
import http.cookiejar
import ipaddress
import re
import socket
import ssl
import threading
import time
import zlib
from dataclasses import dataclass
from typing import TYPE_CHECKING

import anyio
import anyio.to_thread
import httpx

from lemely.runtime.errors import ExternalServiceError, InputError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterator

ALLOWED_HOSTS: frozenset[str] = frozenset(
    {
        "ciegt.pooruli.com",
        "pastpapers.papacambridge.com",
        "www.cambridgeinternational.org",
        "cambridgeinternational.org",
    }
)
USER_AGENT = (
    "Lemely-ingest/1.0 (+https://github.com/LemelyIG/Lemely; educational grade-boundary ingestion)"
)

#: The authority is a bare host name: no port, userinfo, backslash or anything
#: else a URL parser might read differently from httpx.
_RAW_URL = re.compile(r"^https://(?P<host>[A-Za-z0-9.-]+)(?:[/?#].*)?$", re.DOTALL)
_PHASE_TIMEOUT = httpx.Timeout(5.0)


class FetchRefused(InputError):
    """The URL is not one :class:`SafeFetch` may request; nothing was sent."""


class FetchFailed(ExternalServiceError):
    """The request was sent and failed.

    ``code``: ``http_<status>``, ``redirect``, ``too_large``, ``timeout``,
    ``encoding``, ``tls`` or ``network``.
    """

    def __init__(self, code: str, url: str) -> None:
        super().__init__(f"fetch failed ({code}): {url}")
        self.code = code


@dataclass(frozen=True)
class HeadResult:
    status: int
    content_type: str | None
    content_length: int | None


def check_url(url: str) -> httpx.URL:
    """``url`` parsed, or :class:`FetchRefused` unless it meets the module's rules."""
    raw = _RAW_URL.match(url)
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL as exc:
        raise FetchRefused(f"not a valid URL: {url!r}") from exc
    host = raw.group("host").lower() if raw else None
    if (
        host is None
        or host not in ALLOWED_HOSTS
        or parsed.scheme != "https"
        or parsed.host != host
        or parsed.port is not None
        or parsed.userinfo
    ):
        raise FetchRefused(f"refused URL: {url!r}")
    return parsed


def _resolve(host: str) -> list[str]:
    """Every address ``host`` resolves to for an ``https`` connection."""
    infos = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


# IPv6 ranges that carry an IPv4 address inside them (NAT64, local-use NAT64,
# IPv4-compatible, 6to4). Python 3.13+ calls some of these global even when
# they lead to 169.254.169.254 or 127.0.0.1, and 3.12 answers differently, so
# they are refused here whatever they embed.
_EMBEDS_IPV4 = tuple(
    ipaddress.IPv6Network(n) for n in ("64:ff9b::/96", "64:ff9b:1::/48", "::/96", "2002::/16")
)


def _is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether ``address`` may be connected to; never decided by an embedded-IPv4 form."""
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return _is_public(address.ipv4_mapped)
        if any(address in network for network in _EMBEDS_IPV4):
            return False
    return address.is_global


def _pinned(target: httpx.URL, addresses: list[str]) -> list[httpx.URL]:
    """``target`` aimed at each address, IPv4 first; :class:`FetchRefused` unless all are public."""
    try:
        parsed = [ipaddress.ip_address(a) for a in addresses]
    except ValueError as exc:
        raise FetchRefused(f"{target.host} resolved to a non-address") from exc
    if not parsed or not all(_is_public(a) for a in parsed):
        raise FetchRefused(f"{target.host} does not resolve only to public addresses")
    ordered = sorted(dict.fromkeys(parsed), key=lambda a: a.version)
    return [target.copy_with(host=str(a)) for a in ordered]


def _tls_failure(exc: BaseException) -> bool:
    """Whether a connect error came from the TLS handshake (certificate included)."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


class SafeFetch:
    """Fetches under the module's rules. Thread-safe; one per process is enough.

    ``transport`` and ``resolve`` are for tests: the transport is shared by
    every call's client; ``resolve`` (host -> addresses) runs in a worker
    thread that a timeout abandons, so a hung lookup cannot outlast the call.
    """

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        total_timeout: float = 20.0,
        spacing: float = 2.0,
        resolve: Callable[[str], list[str]] = _resolve,
    ) -> None:
        self._transport = transport
        self._resolve = resolve
        self._clock = clock
        self._sleep = sleep
        self._total_timeout = total_timeout
        self._spacing = spacing
        self._last_start: dict[str, float] = {}
        self._lock = threading.Lock()

    def new_client(self) -> httpx.AsyncClient:
        """The client one call uses: nothing it holds outlives the call."""
        no_cookies = http.cookiejar.DefaultCookiePolicy(allowed_domains=[])
        return httpx.AsyncClient(
            transport=self._transport,
            trust_env=False,
            follow_redirects=False,
            timeout=_PHASE_TIMEOUT,
            headers={"User-Agent": USER_AGENT},
            cookies=http.cookiejar.CookieJar(policy=no_cookies),
        )

    def get(self, url: str, *, max_bytes: int, accept: str, timeout: float | None = None) -> bytes:
        """The decoded body of a 2xx answer, at most ``max_bytes`` long.

        ``timeout`` shortens the call's wall-clock bound, the wait for the host's turn
        included, for a caller with less time left than ``total_timeout``.
        """
        target = check_url(url)
        limit = self._total_timeout if timeout is None else min(self._total_timeout, timeout)
        started = self._clock()
        self._wait_turn(target.host)
        left = limit - (self._clock() - started)
        if left <= 0:
            raise FetchFailed("timeout", url)
        return self._run(url, target, functools.partial(_get, url, max_bytes, accept), left)

    def head(self, url: str) -> HeadResult:
        """Status and headers of a ``HEAD``; a redirect or error is reported, not raised."""
        target = check_url(url)
        self._wait_turn(target.host)
        return self._run(url, target, _head, self._total_timeout)

    def _run[T](
        self,
        url: str,
        target: httpx.URL,
        call: Callable[[httpx.URL, _Sent, httpx.AsyncClient], Awaitable[T]],
        limit: float,
    ) -> T:
        host = target.host
        sent = _Sent(headers={"Host": host}, extensions={"sni_hostname": host})

        async def bounded() -> T:
            with anyio.fail_after(limit):
                addresses = await anyio.to_thread.run_sync(
                    self._resolve, host, abandon_on_cancel=True
                )
                candidates = _pinned(target, addresses)
                async with self.new_client() as client:
                    for n, pinned in enumerate(candidates, start=1):
                        try:
                            return await call(pinned, sent, client)
                        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                            # Nothing of the request was sent: try the next
                            # address, unless the handshake itself failed.
                            if _tls_failure(exc):
                                raise FetchFailed("tls", url) from exc
                            if n == len(candidates):
                                raise
                raise AssertionError("_pinned returns at least one address")  # pragma: no cover

        try:
            return anyio.run(bounded)
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise FetchFailed("timeout", url) from exc
        except (httpx.HTTPError, OSError) as exc:
            raise FetchFailed("network", url) from exc

    def _wait_turn(self, host: str) -> None:
        with self._lock:
            last = self._last_start.get(host)
            if last is not None:
                wait = last + self._spacing - self._clock()
                if wait > 0:
                    self._sleep(wait)
            self._last_start[host] = self._clock()


@dataclass(frozen=True)
class _Sent:
    """What names the checked host on a request sent to its address."""

    headers: dict[str, str]
    extensions: dict[str, str]


async def _get(
    url: str, max_bytes: int, accept: str, target: httpx.URL, sent: _Sent, client: httpx.AsyncClient
) -> bytes:
    headers = {**sent.headers, "Accept": accept, "Accept-Encoding": "gzip"}
    async with client.stream(
        "GET", target, headers=headers, extensions=sent.extensions
    ) as response:
        _check_status(response, url)
        decoder = _Decoder(response, max_bytes, url)
        body = bytearray()
        async for raw in response.aiter_raw():
            for piece in decoder.feed(raw):
                body += piece
                if len(body) > max_bytes:
                    raise FetchFailed("too_large", url)
        body += decoder.finish()
        if len(body) > max_bytes:
            raise FetchFailed("too_large", url)
        return bytes(body)


async def _head(target: httpx.URL, sent: _Sent, client: httpx.AsyncClient) -> HeadResult:
    response = await client.head(target, headers=sent.headers, extensions=sent.extensions)
    length = response.headers.get("content-length")
    return HeadResult(
        status=response.status_code,
        content_type=response.headers.get("content-type"),
        content_length=int(length) if length and length.isdigit() else None,
    )


def _check_status(response: httpx.Response, url: str) -> None:
    if response.is_redirect or 300 <= response.status_code < 400:
        raise FetchFailed("redirect", url)
    if not response.is_success:
        raise FetchFailed(f"http_{response.status_code}", url)


class _Decoder:
    """A body's decoded bytes, never more than ``max_bytes + 1`` per piece."""

    def __init__(self, response: httpx.Response, max_bytes: int, url: str) -> None:
        encoding = response.headers.get("content-encoding", "identity").strip().lower()
        if encoding not in {"", "identity", "gzip"}:
            raise FetchFailed("encoding", url)
        self._inflate = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
        self._limit = max_bytes + 1
        self._url = url

    def feed(self, raw: bytes) -> Iterator[bytes]:
        inflate = self._inflate
        if inflate is None:
            yield raw[: self._limit]
            return
        data = raw
        try:
            while data:
                yield inflate.decompress(data, self._limit)
                data = inflate.unconsumed_tail
        except zlib.error as exc:
            raise FetchFailed("encoding", self._url) from exc
        if inflate.unused_data:
            # Bytes after the stream's end: refuse now, before they pile up
            # uncounted (``unused_data`` is not part of the decoded body).
            raise FetchFailed("encoding", self._url)

    def finish(self) -> bytes:
        """What is left once the body has ended; a gzip stream must end exactly there."""
        inflate = self._inflate
        if inflate is None:
            return b""
        try:
            rest = inflate.flush()
        except zlib.error as exc:
            raise FetchFailed("encoding", self._url) from exc
        if not inflate.eof or inflate.unused_data:
            raise FetchFailed("encoding", self._url)
        return rest
