"""The automations' only way out to the internet (phase 4, Task 5).

Every test injects an ``httpx.MockTransport``: nothing here touches the network.
"""

from __future__ import annotations

import gzip
import ipaddress
import socket
import ssl
import time
from typing import TYPE_CHECKING

import anyio
import httpx
import pytest

from lemely.io import safe_fetch
from lemely.io.safe_fetch import (
    ALLOWED_HOSTS,
    USER_AGENT,
    FetchFailed,
    FetchRefused,
    SafeFetch,
)

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable, Iterator

GOOD = "https://ciegt.pooruli.com/igcse/0580/__data.json"
PUBLIC_IP = "93.184.216.34"


def public(_host: str) -> list[str]:
    return [PUBLIC_IP]


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class Chunks(httpx.SyncByteStream, httpx.AsyncByteStream):
    """A body sent in pieces, ``pause`` seconds of real time before each."""

    def __init__(self, chunks: list[bytes], pause: float = 0.0) -> None:
        self.chunks = chunks
        self.sent = 0
        self.pause = pause

    def __iter__(self) -> Iterator[bytes]:
        raise AssertionError("SafeFetch reads bodies asynchronously")

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            if self.pause:
                await anyio.sleep(self.pause)
            self.sent += 1
            yield chunk


def make(
    handler: Callable[[httpx.Request], httpx.Response], total_timeout: float = 20.0
) -> tuple[SafeFetch, list[httpx.Request], FakeClock]:
    seen: list[httpx.Request] = []
    clock = FakeClock()

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    fetch = SafeFetch(
        transport=httpx.MockTransport(record),
        clock=clock,
        sleep=clock.sleep,
        total_timeout=total_timeout,
        resolve=public,
    )
    return fetch, seen, clock


def dribbling_headers(pause: float, times: int) -> SafeFetch:
    """A server that sends header bytes every ``pause`` s, under any per-read timeout."""

    async def handler(_request: httpx.Request) -> httpx.Response:
        for _ in range(times):
            await anyio.sleep(pause)
        return httpx.Response(200, stream=httpx.ByteStream(b"{}"))

    return SafeFetch(transport=httpx.MockTransport(handler), total_timeout=0.3, resolve=public)


def ok(body: bytes = b"{}") -> Callable[[httpx.Request], httpx.Response]:
    return lambda _request: httpx.Response(200, stream=httpx.ByteStream(body))


def test_allowlist_is_exactly_the_four_hosts() -> None:
    assert (
        frozenset(
            {
                "ciegt.pooruli.com",
                "pastpapers.papacambridge.com",
                "www.cambridgeinternational.org",
                "cambridgeinternational.org",
            }
        )
        == ALLOWED_HOSTS
    )


def test_allowed_url_is_fetched_with_the_ingest_user_agent() -> None:
    fetch, seen, _ = make(ok(b'{"a": 1}'))
    assert fetch.get(GOOD, max_bytes=100, accept="application/json") == b'{"a": 1}'
    assert seen[0].headers["user-agent"] == USER_AGENT
    assert USER_AGENT.startswith("Lemely-ingest/1.0 ")
    assert seen[0].headers["accept"] == "application/json"


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/x",
        "https://evil.com/ciegt.pooruli.com",
        "https://localhost/",
        "https://127.0.0.1/",
        "https://169.254.169.254/latest/meta-data/",
    ],
)
def test_wrong_host_is_refused(url: str) -> None:
    fetch, seen, _ = make(ok())
    with pytest.raises(FetchRefused):
        fetch.get(url, max_bytes=100, accept="*/*")
    with pytest.raises(FetchRefused):
        fetch.head(url)
    assert seen == []


@pytest.mark.parametrize(
    "url",
    [
        "https://ciegt.pooruli.com.evil.com/",
        "https://sub.ciegt.pooruli.com/",
        "https://evilciegt.pooruli.com/",
        "https://pooruli.com/",
        "https://www.cambridgeinternational.org.evil.com/Images/x.pdf",
        "https://evil.com\\@ciegt.pooruli.com/",
        "https://evil.com#@ciegt.pooruli.com/",
        "https://ciegt.pooruli.com./",
    ],
)
def test_sub_domain_trick_is_refused(url: str) -> None:
    fetch, seen, _ = make(ok())
    with pytest.raises(FetchRefused):
        fetch.get(url, max_bytes=100, accept="*/*")
    assert seen == []


def test_http_is_refused() -> None:
    fetch, seen, _ = make(ok())
    with pytest.raises(FetchRefused):
        fetch.get("http://ciegt.pooruli.com/", max_bytes=100, accept="*/*")
    assert seen == []


@pytest.mark.parametrize("port", [":8443", ":443", ":80"])
def test_port_is_refused(port: str) -> None:
    fetch, seen, _ = make(ok())
    with pytest.raises(FetchRefused):
        fetch.get(f"https://ciegt.pooruli.com{port}/", max_bytes=100, accept="*/*")
    assert seen == []


@pytest.mark.parametrize(
    "url", ["https://user:pw@ciegt.pooruli.com/", "https://ciegt.pooruli.com@evil.com/"]
)
def test_userinfo_is_refused(url: str) -> None:
    fetch, seen, _ = make(ok())
    with pytest.raises(FetchRefused):
        fetch.get(url, max_bytes=100, accept="*/*")
    assert seen == []


def test_redirect_is_not_followed() -> None:
    fetch, seen, _ = make(
        lambda _r: httpx.Response(302, headers={"location": "https://ciegt.pooruli.com/other"})
    )
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert caught.value.code == "redirect"
    assert len(seen) == 1


def test_head_reports_a_redirect_without_following_it() -> None:
    fetch, seen, _ = make(lambda _r: httpx.Response(301, headers={"location": "https://evil.com/"}))
    result = fetch.head(GOOD)
    assert result.status == 301
    assert len(seen) == 1


def test_head_reports_type_and_length() -> None:
    fetch, seen, _ = make(
        lambda _r: httpx.Response(
            200, headers={"content-type": "application/pdf", "content-length": "1234"}
        )
    )
    result = fetch.head(GOOD)
    assert (result.status, result.content_type, result.content_length) == (
        200,
        "application/pdf",
        1234,
    )
    assert seen[0].method == "HEAD"


def test_http_error_carries_its_status_code() -> None:
    fetch, _, _ = make(lambda _r: httpx.Response(404))
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert caught.value.code == "http_404"


def test_network_error_is_a_fetch_failure() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    fetch, _, _ = make(boom)
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert caught.value.code == "network"


def test_oversize_stream_is_cut() -> None:
    stream = Chunks([b"x" * 1000] * 10)
    fetch, _, _ = make(lambda _r: httpx.Response(200, stream=stream))
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=2500, accept="*/*")
    assert caught.value.code == "too_large"
    assert stream.sent <= 3


def test_body_of_exactly_max_bytes_is_accepted() -> None:
    fetch, _, _ = make(lambda _r: httpx.Response(200, stream=Chunks([b"x" * 1000] * 3)))
    assert len(fetch.get(GOOD, max_bytes=3000, accept="*/*")) == 3000


def test_slow_drip_is_cut() -> None:
    stream = Chunks([b"x"] * 100, pause=0.05)
    fetch, _, _ = make(lambda _r: httpx.Response(200, stream=stream), total_timeout=0.3)
    started = time.monotonic()
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=10_000, accept="*/*")
    assert caught.value.code == "timeout"
    assert time.monotonic() - started < 2.0
    assert stream.sent < 20


def test_dribbled_headers_are_cut_by_the_overall_deadline() -> None:
    fetch = dribbling_headers(0.05, 100)
    started = time.monotonic()
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert caught.value.code == "timeout"
    assert time.monotonic() - started < 2.0


def test_head_has_the_same_overall_deadline() -> None:
    fetch = dribbling_headers(0.05, 100)
    started = time.monotonic()
    with pytest.raises(FetchFailed) as caught:
        fetch.head(GOOD)
    assert caught.value.code == "timeout"
    assert time.monotonic() - started < 2.0


def test_hung_dns_lookup_is_cut_by_the_overall_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(*_args: object, **_kwargs: object) -> list[object]:
        time.sleep(3.0)
        return []

    monkeypatch.setattr(socket, "getaddrinfo", hang)
    fetch = SafeFetch(transport=httpx.MockTransport(ok()), total_timeout=0.5)
    started = time.monotonic()
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert caught.value.code == "timeout"
    assert time.monotonic() - started < 1.5


def test_default_lookup_asks_for_the_host_on_443(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[object, ...]] = []

    def lookup(*args: object, **_kwargs: object) -> list[object]:
        asked.append(args[:2])
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC_IP, 443))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok()(request)

    SafeFetch(transport=httpx.MockTransport(record)).get(GOOD, max_bytes=100, accept="*/*")
    assert asked == [("ciegt.pooruli.com", 443)]
    assert seen[0].url.host == PUBLIC_IP


@pytest.mark.parametrize(
    ("address", "netloc"), [(PUBLIC_IP, PUBLIC_IP), ("2606:2800:220:1::1", "[2606:2800:220:1::1]")]
)
def test_request_goes_to_the_checked_address_under_its_host_name(address: str, netloc: str) -> None:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok()(request)

    fetch = SafeFetch(transport=httpx.MockTransport(record), resolve=lambda _h: [address])
    fetch.get(GOOD + "?x=1", max_bytes=100, accept="*/*")
    fetch.head("https://pastpapers.papacambridge.com/a.pdf")
    get, head = seen
    assert str(get.url) == f"https://{netloc}/igcse/0580/__data.json?x=1"
    assert get.headers["host"] == "ciegt.pooruli.com"
    assert get.extensions["sni_hostname"] == "ciegt.pooruli.com"
    assert head.url.host == address
    assert head.headers["host"] == "pastpapers.papacambridge.com"
    assert head.extensions["sni_hostname"] == "pastpapers.papacambridge.com"


@pytest.mark.parametrize(
    "addresses",
    [
        ["127.0.0.1"],
        ["10.0.0.7"],
        ["169.254.169.254"],
        ["::1"],
        ["fd00::1"],
        [PUBLIC_IP, "192.168.1.1"],
        [],
        # IPv6 forms that embed an IPv4 address are refused outright, whatever
        # the embedded address (Python 3.13+ calls some of them global).
        ["64:ff9b::a9fe:a9fe"],  # NAT64 of 169.254.169.254
        ["64:ff9b::7f00:1"],  # NAT64 of 127.0.0.1
        ["64:ff9b::5db8:d822"],  # NAT64 of a public address
        ["64:ff9b:1::a9fe:a9fe"],  # local-use NAT64
        ["::a9fe:a9fe"],  # IPv4-compatible
        ["::5db8:d822"],
        ["2002:a9fe:a9fe::1"],  # 6to4
        ["2002:5db8:d822::1"],
        [PUBLIC_IP, "64:ff9b::a9fe:a9fe"],
        # IPv4-mapped: the embedded IPv4 must itself be public.
        ["::ffff:169.254.169.254"],
        ["::ffff:127.0.0.1"],
        ["::ffff:10.0.0.7"],
        # The resolver answered something that is not an address.
        ["not-an-address"],
        [PUBLIC_IP, "localhost"],
    ],
)
def test_host_resolving_to_a_non_public_address_is_refused(addresses: list[str]) -> None:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok()(request)

    fetch = SafeFetch(transport=httpx.MockTransport(record), resolve=lambda _h: addresses)
    with pytest.raises(FetchRefused):
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    with pytest.raises(FetchRefused):
        fetch.head("https://pastpapers.papacambridge.com/a.pdf")
    assert seen == []


@pytest.mark.parametrize(
    "address",
    [
        "64:ff9b::a9fe:a9fe",
        "64:ff9b:1::a9fe:a9fe",
        "::a9fe:a9fe",
        "2002:a9fe:a9fe::1",
        "::ffff:169.254.169.254",
        "::ffff:127.0.0.1",
    ],
)
def test_embedded_ipv4_forms_are_refused_whatever_python_calls_global(
    address: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Python versions disagree on is_global for these forms; the check must
    # not depend on it, so pretend every IPv6 address is global.
    monkeypatch.setattr(ipaddress.IPv6Address, "is_global", property(lambda _self: True))
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok()(request)

    fetch = SafeFetch(transport=httpx.MockTransport(record), resolve=lambda _h: [address])
    with pytest.raises(FetchRefused):
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert seen == []


def test_ipv4_mapped_public_address_is_used() -> None:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok()(request)

    mapped = f"::ffff:{PUBLIC_IP}"
    fetch = SafeFetch(transport=httpx.MockTransport(record), resolve=lambda _h: [mapped])
    fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert [ipaddress.ip_address(r.url.host) for r in seen] == [ipaddress.ip_address(mapped)]


V6 = "2606:2800:220:1::1"
V4_OTHER = "93.184.216.35"


def by_address(
    behaviour: dict[str, Callable[[httpx.Request], httpx.Response]],
) -> tuple[SafeFetch, list[str], Callable[[list[str]], None]]:
    """A fetch whose server answers per connected address; ``tried`` lists them in order."""
    tried: list[str] = []
    answer: list[list[str]] = [[]]

    def handler(request: httpx.Request) -> httpx.Response:
        tried.append(request.url.host)
        return behaviour[request.url.host](request)

    fetch = SafeFetch(transport=httpx.MockTransport(handler), resolve=lambda _h: answer[0])

    def set_answer(addresses: list[str]) -> None:
        answer[0] = addresses

    return fetch, tried, set_answer


def unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("[Errno 101] Network is unreachable", request=request)


def connect_timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectTimeout("connect timed out", request=request)


def bad_certificate(request: httpx.Request) -> httpx.Response:
    try:
        raise ssl.SSLCertVerificationError("certificate verify failed")
    except ssl.SSLError as exc:
        raise httpx.ConnectError("certificate verify failed", request=request) from exc


def read_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadError("connection reset", request=request)


def test_aaaa_first_host_with_unreachable_v6_falls_back_to_v4() -> None:
    fetch, tried, answer = by_address({V6: unreachable, PUBLIC_IP: ok()})
    answer([V6, PUBLIC_IP])
    assert fetch.get(GOOD, max_bytes=100, accept="*/*") == b"{}"
    assert tried == [PUBLIC_IP]


def test_ipv4_addresses_are_tried_first_in_resolver_order() -> None:
    fetch, tried, answer = by_address({V6: ok(), PUBLIC_IP: unreachable, V4_OTHER: connect_timeout})
    answer([V6, PUBLIC_IP, V4_OTHER])
    fetch.head(GOOD)
    assert tried == [PUBLIC_IP, V4_OTHER, V6]


def test_every_address_failing_to_connect_is_a_network_failure() -> None:
    fetch, tried, answer = by_address({V6: unreachable, PUBLIC_IP: unreachable})
    answer([V6, PUBLIC_IP])
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert caught.value.code == "network"
    assert tried == [PUBLIC_IP, V6]


@pytest.mark.parametrize("addresses", [[PUBLIC_IP, V4_OTHER], [PUBLIC_IP]])
def test_certificate_failure_does_not_try_the_next_address(addresses: list[str]) -> None:
    fetch, tried, answer = by_address({PUBLIC_IP: bad_certificate, V4_OTHER: ok()})
    answer(addresses)
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert caught.value.code == "tls"
    assert tried == [PUBLIC_IP]


def test_failure_after_the_request_was_sent_is_not_retried() -> None:
    fetch, tried, answer = by_address({PUBLIC_IP: read_error, V4_OTHER: ok()})
    answer([PUBLIC_IP, V4_OTHER])
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert caught.value.code == "network"
    assert tried == [PUBLIC_IP]


def test_an_error_answer_is_not_retried_on_another_address() -> None:
    fetch, tried, answer = by_address({PUBLIC_IP: lambda _r: httpx.Response(503), V4_OTHER: ok()})
    answer([PUBLIC_IP, V4_OTHER])
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert caught.value.code == "http_503"
    assert tried == [PUBLIC_IP]


def test_one_non_public_address_refuses_before_any_connect() -> None:
    fetch, tried, answer = by_address({PUBLIC_IP: ok()})
    answer([PUBLIC_IP, "fd00::1"])
    with pytest.raises(FetchRefused):
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert tried == []


def test_deadline_bounds_the_whole_address_loop() -> None:
    tried: list[str] = []

    async def hang(request: httpx.Request) -> httpx.Response:
        tried.append(request.url.host)
        await anyio.sleep(0.2)
        raise httpx.ConnectTimeout("connect timed out", request=request)

    addresses = [f"93.184.216.{n}" for n in range(30, 40)]
    fetch = SafeFetch(
        transport=httpx.MockTransport(hang), resolve=lambda _h: addresses, total_timeout=0.5
    )
    started = time.monotonic()
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert caught.value.code == "timeout"
    assert time.monotonic() - started < 1.5
    assert 1 < len(tried) < len(addresses)


def test_a_server_inside_the_deadline_is_answered() -> None:
    assert dribbling_headers(0.01, 3).get(GOOD, max_bytes=100, accept="*/*") == b"{}"


def test_each_phase_has_a_five_second_timeout() -> None:
    assert SafeFetch().new_client().timeout == httpx.Timeout(5.0)


def test_certificates_are_verified_and_nothing_is_proxied() -> None:
    client = SafeFetch().new_client()
    transport = client._transport
    assert isinstance(transport, httpx.AsyncHTTPTransport)
    context = transport._pool._ssl_context
    assert context is not None
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert client.trust_env is False
    assert client.follow_redirects is False
    assert client._mounts == {}


def test_no_cookie_is_stored_or_sent() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"set-cookie": "sid=abc; Domain=ciegt.pooruli.com; Path=/"},
            stream=httpx.ByteStream(b"{}"),
        )

    fetch, seen, clock = make(handler)
    fetch.get(GOOD, max_bytes=100, accept="*/*")
    clock.now += 5
    fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert "cookie" not in seen[1].headers
    client = fetch.new_client()
    client.cookies.extract_cookies(
        httpx.Response(
            200,
            headers={"set-cookie": "sid=abc; Path=/"},
            request=httpx.Request("GET", GOOD),
        )
    )
    assert len(client.cookies.jar) == 0


def test_gzip_bomb_is_cut_on_decoded_bytes() -> None:
    bomb = gzip.compress(b"\0" * 50_000_000)
    assert len(bomb) < 100_000
    fetch, _, _ = make(
        lambda _r: httpx.Response(
            200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(bomb)
        )
    )
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=1_000_000, accept="*/*")
    assert caught.value.code == "too_large"


def test_gzip_is_inflated_a_bounded_piece_at_a_time() -> None:
    bomb = gzip.compress(b"\0" * 5_000_000)
    response = httpx.Response(
        200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(bomb)
    )
    decoder = safe_fetch._Decoder(response, 1000, GOOD)
    pieces = decoder.feed(bomb)
    sizes = [len(next(pieces)) for _ in range(5)]
    assert max(sizes) <= 1001


def test_gzip_body_is_decoded() -> None:
    fetch, _, _ = make(
        lambda _r: httpx.Response(
            200,
            headers={"content-encoding": "gzip"},
            stream=httpx.ByteStream(gzip.compress(b"hello" * 100)),
        )
    )
    assert fetch.get(GOOD, max_bytes=500, accept="*/*") == b"hello" * 100


def gzipped(body: bytes) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _r: httpx.Response(
        200, headers={"content-encoding": "gzip"}, stream=httpx.ByteStream(body)
    )


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(gzip.compress(b"hello" * 100)[:-6], id="truncated"),
        pytest.param(gzip.compress(b"hello") + b"trailing", id="trailing-data"),
        pytest.param(gzip.compress(b"hello") + gzip.compress(b"again"), id="second-member"),
    ],
)
def test_malformed_gzip_is_refused(body: bytes) -> None:
    fetch, _, _ = make(gzipped(body))
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=10_000, accept="*/*")
    assert caught.value.code == "encoding"


@pytest.mark.parametrize(
    "first", [[gzip.compress(b"hello") + b"x"], [gzip.compress(b"hello"), b"x"]]
)
def test_gzip_trailing_data_stops_the_read_at_once(first: list[bytes]) -> None:
    stream = Chunks([*first, *([b"x" * 1000] * 1000)])
    fetch, _, _ = make(
        lambda _r: httpx.Response(200, headers={"content-encoding": "gzip"}, stream=stream)
    )
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=10_000, accept="*/*")
    assert caught.value.code == "encoding"
    assert stream.sent == len(first)


def test_corrupt_deflate_data_mid_body_is_refused() -> None:
    body = gzip.compress(bytes(range(256)) * 200)
    corrupt = body[:12] + b"\xff" * 32 + body[44:]
    stream = Chunks([corrupt[:40], corrupt[40:]])
    fetch, _, _ = make(
        lambda _r: httpx.Response(200, headers={"content-encoding": "gzip"}, stream=stream)
    )
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=100_000, accept="*/*")
    assert caught.value.code == "encoding"
    assert stream.sent == 1


def test_unknown_encoding_is_refused() -> None:
    fetch, _, _ = make(
        lambda _r: httpx.Response(
            200, headers={"content-encoding": "br"}, stream=httpx.ByteStream(gzip.compress(b"hi"))
        )
    )
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=500, accept="*/*")
    assert caught.value.code == "encoding"


def test_a_call_timeout_shortens_the_bound() -> None:
    stream = Chunks([b"x"] * 100, pause=0.05)
    fetch, _, _ = make(lambda _r: httpx.Response(200, stream=stream), total_timeout=20.0)
    started = time.monotonic()
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=10_000, accept="*/*", timeout=0.3)
    assert caught.value.code == "timeout"
    assert time.monotonic() - started < 2.0


def test_waiting_for_the_host_counts_against_the_call_timeout() -> None:
    fetch, seen, clock = make(ok())
    fetch.get(GOOD, max_bytes=100, accept="*/*")
    clock.now += 0.5
    with pytest.raises(FetchFailed) as caught:
        fetch.get(GOOD, max_bytes=100, accept="*/*", timeout=1.0)  # the turn alone takes 1.5 s
    assert caught.value.code == "timeout"
    assert len(seen) == 1
    clock.now += 3.0
    assert fetch.get(GOOD, max_bytes=100, accept="*/*", timeout=1.0)


def test_requests_to_one_host_are_two_seconds_apart() -> None:
    fetch, seen, clock = make(ok())
    fetch.get(GOOD, max_bytes=100, accept="*/*")
    clock.now += 0.5
    fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert clock.slept == [pytest.approx(1.5)]
    fetch.head("https://pastpapers.papacambridge.com/x.pdf")
    assert clock.slept == [pytest.approx(1.5)]
    clock.now += 3.0
    fetch.head(GOOD)
    assert clock.slept == [pytest.approx(1.5)]
    assert len(seen) == 4


def test_environment_proxy_and_netrc_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("NETRC", "/dev/null")
    fetch, seen, _ = make(ok())
    assert fetch.new_client().trust_env is False
    fetch.get(GOOD, max_bytes=100, accept="*/*")
    assert "authorization" not in seen[0].headers
