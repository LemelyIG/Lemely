"""``POST /api/me/avatar`` validates an upload on the server, by content (#303).

The route used to open the bytes in the web process with ``Image.open`` and no
``formats=``, so a format Pillow decodes while opening (an ICO that wraps a PNG,
say) ran inside the request, and a PNG far bigger than any avatar needed was
stored because only Pillow's own bomb error, at about 179 megapixels, stopped
it. These tests prove the allowlist now sits at the server layer:

* a declared type outside PNG, JPEG and WEBP is a 415;
* bytes whose content is not the declared type are a 415, and the plugin that
  would have opened them (the ICO decoder) never runs;
* bytes over the byte cap are a 413, and an image over the pixel cap is a 422;
* a good image is still stored.

No database: the profile mirror is an in-memory fake, so these run anywhere.
"""

from __future__ import annotations

import os
import struct
import sys
import uuid
import zlib
from io import BytesIO
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient
from PIL import IcoImagePlugin, Image

from lemely.db.models.enums import Role
from lemely.db.models.users import User
from lemely.io.scan_limits import ScanRejectedError, ScanUnsupportedFormatError
from lemely.runtime import sandbox
from lemely.runtime.config import Settings, load_settings
from lemely.runtime.sandbox import SandboxBusy, SandboxCrash
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_settings,
    get_storage_backend,
    get_user_mirror,
)
from tests.fakes_worker_bombs import peak_rss_bytes, reset_peak_rss
from tests.sandbox_fixtures import in_process_sandbox, sandboxed  # noqa: F401
from tests.storage_fakes import FakeStorageBackend

if TYPE_CHECKING:
    from collections.abc import Iterator


class _MemoryMirror:
    """The two ``UserMirror`` methods the avatar route calls, over one in-memory user."""

    def __init__(self, user: User) -> None:
        self.user = user

    def get_by_id(self, user_id: uuid.UUID) -> User | None:
        return self.user if user_id == self.user.id else None

    def set_avatar_path(self, user_id: uuid.UUID, path: str | None) -> None:
        if user_id == self.user.id:
            self.user.avatar_path = path


class _Harness:
    def __init__(self, client: TestClient, mirror: _MemoryMirror, storage: FakeStorageBackend):
        self.client = client
        self.mirror = mirror
        self.storage = storage

    def post(self, data: bytes, content_type: str, name: str = "avatar.png"):
        return self.client.post("/api/me/avatar", files={"image": (name, data, content_type)})

    def stored(self) -> list[str]:
        bucket = load_settings().storage.avatar_bucket
        return [path for (b, path) in self.storage._objects if b == bucket]


@pytest.fixture
def harness() -> Iterator[_Harness]:
    app = create_app()
    user = User(
        id=uuid.uuid4(),
        email="avatar@example.com",
        role=Role.student,
        timezone_is_explicit=False,
    )
    mirror = _MemoryMirror(user)
    storage = FakeStorageBackend()
    app.dependency_overrides[get_auth_context] = lambda: AuthContext(
        user_id=str(user.id), role=Role.student.value
    )
    app.dependency_overrides[get_user_mirror] = lambda: mirror
    app.dependency_overrides[get_storage_backend] = lambda: storage
    yield _Harness(TestClient(app), mirror, storage)
    app.dependency_overrides.clear()


def _png_bytes(size: tuple[int, int] = (4, 4)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color=(10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _chunk(kind: bytes, body: bytes) -> bytes:
    crc = zlib.crc32(kind + body) & 0xFFFFFFFF
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)


def _png_declaring(width: int, height: int, *, colour_type: int = 2) -> bytes:
    """A valid PNG whose header says ``width`` x ``height`` and whose pixels are empty.

    Cheap to build whatever the size: the header is all Pillow reads to open
    and ``verify()`` it, so no test allocates the image it describes.
    """
    header = struct.pack(">IIBBBBB", width, height, 8, colour_type, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", zlib.compress(b""))
        + _chunk(b"IEND", b"")
    )


def _ico_wrapping_a_png() -> bytes:
    """An ICO whose one entry is a PNG: Pillow's ICO opener decodes that PNG while opening."""
    buf = BytesIO()
    Image.new("RGB", (256, 256), color=(1, 2, 3)).save(buf, format="ICO", sizes=[(256, 256)])
    data = buf.getvalue()
    assert data[:4] == b"\x00\x00\x01\x00"
    assert b"\x89PNG" in data
    return data


def _gif_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (4, 4), color=(1, 2, 3)).save(buf, format="GIF")
    return buf.getvalue()


def _jpeg_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (4, 4), color=(1, 2, 3)).save(buf, format="JPEG")
    return buf.getvalue()


def _webp_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (4, 4), color=(1, 2, 3)).save(buf, format="WEBP")
    return buf.getvalue()


def _real_png(width: int, height: int) -> bytes:
    """A real RGB PNG of ``width`` x ``height`` black pixels, built a row at a time.

    Unlike :func:`_png_declaring` its pixels are all there, so a decoder that
    opens it really does allocate the image. Small on the wire (zeros compress
    to almost nothing) and never held whole in memory while it is built.
    """
    row = b"\x00" * (1 + width * 3)
    compressor = zlib.compressobj(1)
    parts = [compressor.compress(row) for _ in range(height)]
    parts.append(compressor.flush())
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", header)
        + _chunk(b"IDAT", b"".join(parts))
        + _chunk(b"IEND", b"")
    )


def _ico_around(png: bytes) -> bytes:
    """An ICO with one entry, the PNG ``png``: Pillow decodes the PNG while opening the ICO."""
    directory = struct.pack("<HHH", 0, 1, 1)
    entry = struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 22)
    return directory + entry + png


# ---------------------------------------------------------------------------
# An allowed image still works, with the check in a real child and in process.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "content_type", "extension"),
    [
        (_png_bytes(), "image/png", ".png"),
        (_jpeg_bytes(), "image/jpeg", ".jpg"),
        (_webp_bytes(), "image/webp", ".webp"),
    ],
    ids=["png", "jpeg", "webp"],
)
def test_allowed_image_is_stored_with_the_check_in_a_real_worker(
    harness: _Harness,
    sandboxed: None,  # noqa: F811
    data: bytes,
    content_type: str,
    extension: str,
) -> None:
    resp = harness.post(data, content_type)

    assert resp.status_code == 200
    stored = harness.stored()
    assert len(stored) == 1
    assert stored[0].endswith(extension)
    assert harness.mirror.user.avatar_path == stored[0]


def test_allowed_image_is_stored_in_process(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
) -> None:
    resp = harness.post(_png_bytes(), "image/png")

    assert resp.status_code == 200
    assert len(harness.stored()) == 1


# ---------------------------------------------------------------------------
# Disallowed declared type.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "content_type",
    ["image/gif", "image/svg+xml", "image/x-icon", "image/bmp", "text/html", "application/pdf", ""],
)
def test_declared_type_outside_the_allowlist_is_415(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
    content_type: str,
) -> None:
    resp = harness.post(_png_bytes(), content_type)

    assert resp.status_code == 415
    assert harness.stored() == []
    assert harness.mirror.user.avatar_path is None


# ---------------------------------------------------------------------------
# Mislabelled content.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "content_type"),
    [
        (_gif_bytes(), "image/png"),
        (_jpeg_bytes(), "image/png"),
        (_png_bytes(), "image/jpeg"),
        (_webp_bytes(), "image/png"),
        (_ico_wrapping_a_png(), "image/png"),
        (b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>", "image/png"),
    ],
    ids=["gif-as-png", "jpeg-as-png", "png-as-jpeg", "webp-as-png", "ico-as-png", "svg-as-png"],
)
def test_content_that_is_not_the_declared_type_is_refused(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
    data: bytes,
    content_type: str,
) -> None:
    resp = harness.post(data, content_type)

    # 415 when Pillow recognises another image format, 422 when it recognises none.
    assert resp.status_code in (415, 422)
    assert harness.stored() == []
    assert harness.mirror.user.avatar_path is None


def test_a_gif_declared_png_keeps_its_415(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
) -> None:
    resp = harness.post(_gif_bytes(), "image/png")

    assert resp.status_code == 415
    assert "does not match" in resp.json()["detail"]


def test_ico_declared_png_is_refused_and_the_ico_opener_never_runs(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pillow's ICO opener decodes the image it wraps while *opening* it (#303).

    No ICO plugin may run: the bytes are named from their first bytes and
    refused. The spy sits on the plugin's ``_open``, which ``Image.open`` calls
    once the plugin claims the bytes. It sees only this process, which is where
    the check runs with the sandbox off; the same proof from inside a real
    worker child is ``test_the_ico_opener_never_runs_inside_the_worker`` below.
    """
    opened: list[int] = []
    real_open = IcoImagePlugin.IcoImageFile._open

    def spy(self: IcoImagePlugin.IcoImageFile) -> None:
        opened.append(1)
        real_open(self)

    monkeypatch.setattr(IcoImagePlugin.IcoImageFile, "_open", spy)

    resp = harness.post(_ico_wrapping_a_png(), "image/png")

    assert resp.status_code == 415
    assert opened == []
    assert harness.stored() == []


def test_the_web_process_never_opens_the_upload_with_pillow(
    harness: _Harness,
    sandboxed: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the worker on, the request's own process does not decode user bytes (#303)."""
    calls: list[object] = []
    real_open = Image.open

    def spy(*args: object, **kwargs: object) -> object:
        calls.append(args)
        return real_open(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Image, "open", spy)

    resp = harness.post(_png_bytes(), "image/png")

    assert resp.status_code == 200
    assert calls == []


# ---------------------------------------------------------------------------
# Size.
# ---------------------------------------------------------------------------


def test_body_over_the_byte_cap_is_413(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
) -> None:
    small = load_settings().model_dump()
    small["storage"] = {**small["storage"], "avatar_max_bytes": 16}
    harness.client.app.dependency_overrides[get_settings] = lambda: Settings.model_validate(small)  # type: ignore[union-attr]

    resp = harness.post(_png_bytes(), "image/png")

    assert resp.status_code == 413
    assert harness.stored() == []


@pytest.mark.parametrize(
    ("width", "height"),
    [(8000, 8000), (6500, 6500)],
    ids=["64Mpx", "42Mpx"],
)
def test_png_over_the_pixel_cap_is_422(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
    width: int,
    height: int,
) -> None:
    """Few bytes, tens of megapixels: refused from the header, nothing stored."""
    data = _png_declaring(width, height)
    assert len(data) < 1024

    resp = harness.post(data, "image/png")

    assert resp.status_code == 422
    assert harness.stored() == []
    assert harness.mirror.user.avatar_path is None


def test_png_far_over_pillows_own_bomb_limit_is_422(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
) -> None:
    resp = harness.post(_png_declaring(20000, 20000, colour_type=0), "image/png")

    assert resp.status_code == 422
    assert harness.stored() == []


def test_png_at_a_sensible_size_is_stored(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
) -> None:
    resp = harness.post(_png_declaring(1024, 1024), "image/png")

    assert resp.status_code == 200
    assert len(harness.stored()) == 1


def test_garbage_bytes_with_an_image_type_are_422(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
) -> None:
    resp = harness.post(b"not actually a png", "image/png")

    assert resp.status_code == 422
    assert harness.stored() == []


def test_png_with_a_corrupt_checksum_is_422_not_500(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
) -> None:
    data = bytearray(_png_declaring(4, 4))
    # Flip a byte of the IHDR chunk's body: its stored CRC no longer matches.
    data[16] ^= 0xFF

    resp = harness.post(bytes(data), "image/png")

    assert resp.status_code == 422
    assert harness.stored() == []


# ---------------------------------------------------------------------------
# The check runs in the extraction worker's child, and refuses there (#303).
# ---------------------------------------------------------------------------

_MB = 1024 * 1024
_PROBE = "tests.sandbox_targets.avatar_check_probe"


def _probe(data: bytes, image_format: str = "PNG", *, naive: bool = False) -> dict[str, object]:
    """Run :func:`tests.sandbox_targets.avatar_check_probe` in the extraction worker's child."""
    result = sandbox.EXTRACTION_WORKER.call(
        _PROBE, data, image_format, naive, timeout=60.0, result_type=dict
    )
    assert sandbox.EXTRACTION_WORKER.last_outcome == "ok"
    return result


def test_the_route_checks_an_image_in_the_extraction_worker(
    harness: _Harness,
    sandboxed: None,  # noqa: F811
) -> None:
    resp = harness.post(_png_bytes(), "image/png")

    assert resp.status_code == 200
    child = sandbox.EXTRACTION_WORKER.pid()
    assert child is not None
    assert child != os.getpid()
    assert sandbox.EXTRACTION_WORKER.last_outcome == "ok"
    # The interactive worker (preview and crop) is not used, so a profile
    # picture never queues behind a preview.
    assert sandbox.INTERACTIVE_WORKER.pid() is None


@pytest.mark.parametrize(
    ("data", "status"),
    [
        (_ico_wrapping_a_png(), 415),
        (_gif_bytes(), 415),
        (_png_declaring(8000, 8000), 422),
        (b"not actually a png", 422),
    ],
    ids=["ico", "gif", "64Mpx", "garbage"],
)
def test_the_worker_refuses_what_the_route_would_otherwise_have_stored(
    harness: _Harness,
    sandboxed: None,  # noqa: F811
    data: bytes,
    status: int,
) -> None:
    """A refusal made in the child reaches the client intact: ``rejected``, not a crash."""
    resp = harness.post(data, "image/png")

    assert resp.status_code == status
    assert sandbox.EXTRACTION_WORKER.last_outcome == "rejected"
    child = sandbox.EXTRACTION_WORKER.pid()
    assert child is not None
    assert child != os.getpid()
    assert harness.stored() == []
    assert harness.mirror.user.avatar_path is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="VmHWM is Linux-only")
@pytest.mark.usefixtures("sandboxed")
def test_the_ico_opener_never_runs_inside_the_worker() -> None:
    """The spy sits in the child: an ICO around a real PNG is named, not opened.

    Control first, in the same child: the bare ``Image.open`` the route used to
    run in the web process does run the ICO opener and decodes the wrapped
    image, so the child's peak grows by tens of megabytes. Through the avatar
    check the opener never runs and the peak barely moves.
    """
    ico = _ico_around(_real_png(5000, 5000))

    naive = _probe(ico, naive=True)
    assert naive["pid"] != os.getpid()
    assert naive["ico_opener_runs"] == 1
    assert isinstance(naive["rss_growth"], int)
    assert naive["rss_growth"] > 50 * _MB

    checked = _probe(ico)
    assert checked["pid"] == naive["pid"]
    assert checked["ico_opener_runs"] == 0
    assert checked["refusal"] == "ScanUnsupportedFormatError"
    assert checked["reason"] == "format_not_allowed"
    assert isinstance(checked["rss_growth"], int)
    assert checked["rss_growth"] < 16 * _MB


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="VmHWM is Linux-only")
@pytest.mark.usefixtures("sandboxed")
def test_an_oversize_image_is_refused_inside_the_worker_before_it_is_decoded() -> None:
    """64 Mpx of real pixels: refused from the header, in the child, without allocating them."""
    big = _real_png(8000, 8000)
    assert len(big) < 2 * _MB

    result = _probe(big)

    assert result["pid"] != os.getpid()
    assert result["refusal"] == "ScanTooLargeError"
    assert result["reason"] == "image_px"
    assert isinstance(result["rss_growth"], int)
    assert result["rss_growth"] < 16 * _MB


@pytest.mark.usefixtures("sandboxed")
def test_a_format_outside_the_declared_one_is_refused_inside_the_worker() -> None:
    for data, image_format in [
        (_gif_bytes(), "PNG"),
        (_jpeg_bytes(), "PNG"),
        (_png_bytes(), "JPEG"),
        (_webp_bytes(), "PNG"),
    ]:
        result = _probe(data, image_format)
        assert result["pid"] != os.getpid()
        assert result["refusal"] == "ScanUnsupportedFormatError"
        assert result["reason"] == "format_not_allowed"

    ok = _probe(_png_bytes())
    assert (ok["refusal"], ok["reason"]) == (None, None)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="VmHWM is Linux-only")
def test_a_heavy_ico_upload_does_not_grow_the_web_process(
    harness: _Harness,
    sandboxed: None,  # noqa: F811
) -> None:
    """The report's case, end to end: an ICO around a 64 Mpx PNG, declared ``image/png``.

    The web process's own peak is measured, not the child's. Before the fix it
    opened the bytes itself and grew by hundreds of megabytes; now it hands them
    to the worker and answers 415.
    """
    assert harness.post(_png_bytes(), "image/png").status_code == 200  # a warm worker
    heavy = _ico_around(_real_png(8000, 8000))
    assert len(heavy) < 2 * _MB

    before = reset_peak_rss()
    resp = harness.post(heavy, "image/png")
    grown = peak_rss_bytes() - before

    assert resp.status_code == 415
    assert grown < 32 * _MB, f"the web process grew by {grown / _MB:.0f} MB"
    assert sandbox.EXTRACTION_WORKER.last_outcome == "rejected"


# ---------------------------------------------------------------------------
# The worker's failures are answered, not leaked.
# ---------------------------------------------------------------------------


def test_busy_worker_is_503_and_nothing_is_stored(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def busy(*args: object, **kwargs: object) -> None:
        raise SandboxBusy

    monkeypatch.setattr(sandbox.EXTRACTION_WORKER, "call", busy)

    resp = harness.post(_png_bytes(), "image/png")

    assert resp.status_code == 503
    assert harness.stored() == []


def test_crashed_worker_is_422_with_a_fixed_message(
    harness: _Harness,
    in_process_sandbox: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def crash(*args: object, **kwargs: object) -> None:
        raise SandboxCrash("worker secret detail", reason="crash")

    monkeypatch.setattr(sandbox.EXTRACTION_WORKER, "call", crash)

    resp = harness.post(_png_bytes(), "image/png")

    assert resp.status_code == 422
    assert "secret" not in resp.text
    assert harness.stored() == []


# ---------------------------------------------------------------------------
# The worker target itself.
# ---------------------------------------------------------------------------


def test_check_avatar_bytes_accepts_each_allowed_format() -> None:
    from lemely.io.scan_limits import check_avatar_bytes

    check_avatar_bytes(_png_bytes(), "PNG")
    check_avatar_bytes(_jpeg_bytes(), "JPEG")
    check_avatar_bytes(_webp_bytes(), "WEBP")


def test_check_avatar_bytes_names_another_format_from_its_first_bytes() -> None:
    from lemely.io.scan_limits import check_avatar_bytes

    with pytest.raises(ScanUnsupportedFormatError):
        check_avatar_bytes(_ico_wrapping_a_png(), "PNG")
    with pytest.raises(ScanUnsupportedFormatError):
        check_avatar_bytes(_jpeg_bytes(), "PNG")


def test_check_avatar_bytes_gives_every_refusal_a_reason() -> None:
    from lemely.io.scan_limits import check_avatar_bytes

    for data, image_format in [
        (b"nope", "PNG"),
        (_png_declaring(8000, 8000), "PNG"),
        (_gif_bytes(), "PNG"),
    ]:
        with pytest.raises(ScanRejectedError) as raised:
            check_avatar_bytes(data, image_format)
        assert raised.value.reason != "unspecified"
