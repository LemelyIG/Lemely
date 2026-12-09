"""What an uploaded corpus file must be before it becomes immutable.

A file is judged by its bytes, never by its name. Every refusal has a stable
code. A worker failure is not a refusal: it propagates, so the caller can retry.
"""

from __future__ import annotations

import contextlib
import io
import pickle
import random
import struct
import threading
import time
import warnings
import zipfile
import zlib
from collections.abc import Callable
from pathlib import Path

import pymupdf
import pytest
from PIL import Image, ImageFile

from lemely.io import corpus_verify
from lemely.io.corpus_verify import CorpusFileRejected, FileFacts, verify_file
from lemely.runtime import sandbox
from tests.sandbox_fixtures import in_process_sandbox, sandboxed  # noqa: F401

PDF, ZIP, PNG, JPEG, CSV, MP3 = (
    "application/pdf",
    "application/zip",
    "image/png",
    "image/jpeg",
    "text/csv",
    "audio/mpeg",
)
_MP3_FRAME = b"\xff\xfb\x90\x00" + b"\x00" * 413


def pdf_bytes(pages: int = 1, **save: object) -> bytes:
    with pymupdf.open() as doc:
        for _ in range(pages):
            doc.new_page(width=72, height=72)
        data: bytes = doc.tobytes(**save)
        return data


def image_bytes(fmt: str, size: tuple[int, int] = (4, 4)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size).save(out, fmt)
    return out.getvalue()


def zip_bytes(
    entries: list[tuple[str | zipfile.ZipInfo, bytes]], method: int = zipfile.ZIP_DEFLATED
) -> bytes:
    out = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with zipfile.ZipFile(out, "w", method) as archive:
            for name, data in entries:
                archive.writestr(name, data)
    return out.getvalue()


@pytest.fixture
def verify(tmp_path: Path, in_process_sandbox: None) -> Callable[[bytes, str], FileFacts]:  # noqa: F811
    def run(data: bytes, content_type: str) -> FileFacts:
        path = tmp_path / "file"
        path.write_bytes(data)
        return verify_file(path, content_type=content_type)

    return run


Verify = Callable[[bytes, str], FileFacts]


def refused(verify: Verify, data: bytes, content_type: str) -> str:
    with pytest.raises(CorpusFileRejected) as caught:
        verify(data, content_type)
    assert corpus_verify.REJECT_MESSAGES[caught.value.code]
    return caught.value.code


# ── accepted ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("data", "content_type", "pages"),
    [
        # A PDF carries a random trailer /ID, so its default id (the bytes) differs per process
        # and pytest-xdist workers would collect different test lists: name these cases.
        pytest.param(pdf_bytes(1), PDF, 1, id="pdf-1-page"),
        pytest.param(pdf_bytes(3), PDF, 3, id="pdf-3-pages"),
        (image_bytes("PNG"), PNG, None),
        (image_bytes("JPEG"), JPEG, None),
        (b"a,b\n1,2\n", CSV, None),
        (b"\xef\xbb\xbfa,\xc3\xa9\r\n", CSV, None),
        (_MP3_FRAME, MP3, None),
        (b"ID3\x04\x00\x00\x00\x00\x00\x00" + _MP3_FRAME, MP3, None),
    ],
)
def test_a_good_file_is_accepted(
    verify: Verify, data: bytes, content_type: str, pages: int | None
) -> None:
    assert verify(data, content_type) == FileFacts(pages=pages)


def test_500_pages_is_the_limit(verify: Verify) -> None:
    assert verify(pdf_bytes(500), PDF) == FileFacts(pages=500)


# ── the declared type ────────────────────────────────────────────────────────


def test_zip_is_not_an_accepted_type() -> None:
    assert {PDF, PNG, JPEG, CSV, MP3} == corpus_verify.ALLOWED_TYPES


def _end_record(entries: int, directory_size: int, directory_at: int, comment: bytes) -> bytes:
    return struct.pack(
        "<4s4H2LH", b"PK\x05\x06", 0, 0, entries, entries, directory_size, directory_at,
        len(comment),
    ) + comment  # fmt: skip


_A_ZIP = zip_bytes([("qp.pdf", b"%PDF-1.7 hello")])


def _as_zip64(data: bytes) -> bytes:
    """``data`` with its end record moved to ZIP64: the classic one says only "see ZIP64"."""
    at = data.rindex(b"PK\x05\x06")
    entries, size, offset = struct.unpack_from("<2xH2L", data, at + 8)
    body = data[:at]
    record = struct.pack(
        "<4sQ2H2L4Q", b"PK\x06\x06", 44, 45, 45, 0, 0, entries, entries, size, offset
    )
    locator = struct.pack("<4sLQL", b"PK\x06\x07", 0, len(body), 1)
    classic = struct.pack(
        "<4s4H2LH", b"PK\x05\x06", 0, 0, 0xFFFF, 0xFFFF, 0xFFFFFFFF, 0xFFFFFFFF, 0
    )
    return body + record + locator + classic


_ZIP_SHAPED = {
    "deflated": _A_ZIP,
    "stored": zip_bytes([("qp.pdf", b"%PDF-1.7")], zipfile.ZIP_STORED),
    "empty": _end_record(0, 0, 0, b""),
    "spanned": b"PK\x07\x08" + _A_ZIP,
    "truncated after its first entry": _A_ZIP[: _A_ZIP.index(b"PK\x01\x02")],
    "spanned, truncated": b"PK\x07\x08" + _A_ZIP[: _A_ZIP.index(b"PK\x01\x02")],
    "appended, from a second disk": pdf_bytes()
    + _A_ZIP[: _A_ZIP.rindex(b"PK\x05\x06") + 4]
    + b"\x01\x00\x01\x00"
    + _A_ZIP[_A_ZIP.rindex(b"PK\x05\x06") + 8 :],
    "after a pdf": pdf_bytes() + _A_ZIP,
    "after a png, then junk": image_bytes("PNG") + _A_ZIP + b"\0" * 100,
    "after csv text": b"a,b\n" + _A_ZIP,
    "appended, then a stray end signature": pdf_bytes() + _A_ZIP + b"%PK\x05\x06 tail",
    "appended, then a stray end record": pdf_bytes() + _A_ZIP + _end_record(0, 0, 0, b""),
    "ZIP64, appended": pdf_bytes() + _as_zip64(_A_ZIP),
}


@pytest.mark.parametrize("data", list(_ZIP_SHAPED.values()), ids=list(_ZIP_SHAPED))
@pytest.mark.parametrize("declared", [PDF, ZIP, PNG, JPEG, CSV, MP3])
def test_a_zip_is_refused_whatever_was_declared(verify: Verify, data: bytes, declared: str) -> None:
    assert refused(verify, data, declared) == "zip_not_accepted"


def test_the_zip64_case_is_a_zip_a_reader_opens() -> None:
    with zipfile.ZipFile(io.BytesIO(_as_zip64(_A_ZIP))) as archive:
        assert archive.read("qp.pdf") == b"%PDF-1.7 hello"


def test_zip_signatures_inside_a_pdf_are_not_a_zip(verify: Verify) -> None:
    """Real exam PDFs carry ``PK`` bytes in compressed streams; only a real end record counts."""
    loose = b"PK\x03\x04 PK\x01\x02 " + _end_record(1, 46, 0, b"x" * 9)
    body = b"<</Length %d>>stream\n" % len(loose) + loose + b"\nendstream"
    data = _raw_pdf({**_catalog(), 8: body})
    assert verify(data + b"%" + _end_record(1, 46, 0, b""), PDF) == FileFacts(pages=1)


@pytest.mark.parametrize("content_type", ["text/html", "image/svg+xml", "", "APPLICATION/PDF"])
def test_an_unlisted_type_is_refused(verify: Verify, content_type: str) -> None:
    assert refused(verify, pdf_bytes(), content_type) == "type_not_allowed"


@pytest.mark.parametrize(
    ("data", "actual"),
    [
        pytest.param(pdf_bytes(), PDF, id="pdf"),  # a random trailer /ID: name it (see above)
        (image_bytes("PNG"), PNG),
        (image_bytes("JPEG"), JPEG),
        (_MP3_FRAME, MP3),
        (b"ID3\x04\x00\x00\x00\x00\x00\x00", MP3),
    ],
)
@pytest.mark.parametrize("declared", [PDF, PNG, JPEG, CSV, MP3])
def test_the_magic_must_match_the_declared_type(
    verify: Verify, data: bytes, actual: str, declared: str
) -> None:
    if actual != declared:
        assert refused(verify, data, declared) == "type_mismatch"


@pytest.mark.parametrize("declared", [PNG, JPEG, MP3, CSV])
def test_a_pdf_polyglot_is_refused(verify: Verify, declared: str) -> None:
    """A reader accepts ``%PDF-`` anywhere in the first KiB, whatever comes before it."""
    prefix = {
        PNG: b"\x89PNG\r\n\x1a\n",
        JPEG: b"\xff\xd8\xff\xe0",
        MP3: b"ID3\x04\x00\x00\x00\x00\x00\x00",
        CSV: b"a,b\n",
    }[declared]
    assert refused(verify, prefix + pdf_bytes(), declared) == "type_mismatch"


def test_an_empty_file_is_refused(verify: Verify) -> None:
    for content_type in (PDF, PNG, JPEG, MP3, CSV):
        assert refused(verify, b"", content_type) == "type_mismatch"


# ── PDF ──────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("password", ["", "secret"])
def test_an_encrypted_pdf_is_refused(verify: Verify, password: str) -> None:
    data = pdf_bytes(
        encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw="owner-password"
    )
    assert refused(verify, data, PDF) == "pdf_encrypted"


def test_501_pages_is_refused(verify: Verify) -> None:
    assert refused(verify, pdf_bytes(501), PDF) == "pdf_pages"


def test_a_pdf_that_understates_its_pages_is_refused(verify: Verify) -> None:
    """The real tree is walked: ``/Count`` is whatever the writer says."""
    data = pdf_bytes(501).replace(b"/Count 501", b"/Count 1  ")
    assert b"/Count 1  " in data
    assert refused(verify, data, PDF) in {"pdf_pages", "pdf_unreadable"}


def test_a_pdf_with_no_pages_is_refused(verify: Verify) -> None:
    body = b"%PDF-1.4\n"
    offsets = []
    for obj in (b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Kids[]/Count 0>>"):
        offsets.append(len(body))
        body += b"%d 0 obj%sendobj\n" % (len(offsets), obj)
    xref = len(body)
    body += b"xref\n0 3\n0000000000 65535 f \n"
    body += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    body += b"trailer<</Size 3/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % xref
    assert refused(verify, body, PDF) == "pdf_pages"


def test_an_unreadable_pdf_is_refused(verify: Verify) -> None:
    assert refused(verify, b"%PDF-1.7\nnothing here", PDF) == "pdf_unreadable"


def test_nothing_is_rendered(verify: Verify, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_a: object, **_k: object) -> None:
        raise AssertionError("a corpus check must not render")

    pdf, png = pdf_bytes(2), image_bytes("PNG")
    monkeypatch.setattr(pymupdf.Page, "get_pixmap", forbidden)
    monkeypatch.setattr(ImageFile.ImageFile, "load", forbidden)
    assert verify(pdf, PDF).pages == 2
    verify(png, PNG)


# ── the worker ───────────────────────────────────────────────────────────────


def test_pdf_and_images_are_opened_in_the_worker(tmp_path: Path, sandboxed: None) -> None:  # noqa: F811
    path = tmp_path / "f"
    for data, content_type in ((pdf_bytes(2), PDF), (image_bytes("PNG"), PNG)):
        path.write_bytes(data)
        verify_file(path, content_type=content_type)
        assert sandbox.EXTRACTION_WORKER.last_outcome == "ok"
    path.write_bytes(pdf_bytes(501))
    with pytest.raises(CorpusFileRejected) as caught:
        verify_file(path, content_type=PDF)
    assert caught.value.code == "pdf_pages"
    assert sandbox.EXTRACTION_WORKER.last_outcome == "rejected"


def test_a_worker_timeout_is_not_a_refusal(
    tmp_path: Path,
    sandboxed: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(corpus_verify, "PDF_TARGET", "tests.sandbox_targets.hang")
    path = tmp_path / "f"
    path.write_bytes(pdf_bytes())
    with pytest.raises(sandbox.SandboxTimeout):
        verify_file(path, content_type=PDF, timeout=1.0)


def test_memory_exhaustion_is_not_a_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def exhausted(*_a: object, **_k: object) -> None:
        raise MemoryError

    monkeypatch.setattr(pymupdf, "open", exhausted)
    path = tmp_path / "f"
    path.write_bytes(b"%PDF-1.7")
    with pytest.raises(MemoryError):
        corpus_verify.check_pdf(str(path))


def test_a_refusal_survives_pickling() -> None:
    again = pickle.loads(pickle.dumps(CorpusFileRejected("pdf_pages")))  # noqa: S301
    assert again.code == "pdf_pages"


# ── images ───────────────────────────────────────────────────────────────────


def png_header(width: int, height: int) -> bytes:
    import zlib

    ihdr = b"IHDR" + struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    chunk = struct.pack(">I", 13) + ihdr + struct.pack(">I", zlib.crc32(ihdr))
    idat = b"IDAT" + zlib.compress(b"")
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk
        + struct.pack(">I", len(idat) - 4)
        + idat
        + struct.pack(">I", zlib.crc32(idat))
    )


def test_an_image_over_the_pixel_cap_is_refused(verify: Verify) -> None:
    assert refused(verify, png_header(8000, 8000), PNG) == "image_too_large"
    assert refused(verify, png_header(60_000, 60_000), PNG) == "image_too_large"


def test_an_unreadable_image_is_refused(verify: Verify) -> None:
    assert refused(verify, b"\x89PNG\r\n\x1a\nnope", PNG) == "image_unreadable"
    assert refused(verify, b"\xff\xd8\xff\xe0nope", JPEG) == "image_unreadable"


# ── CSV and MP3 ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "data",
    [b"a,b\x00c\n", b"a,\xff\n", b"a," + b"x" * 70_000 + b"\xe9\n", b"a,b\xc3"],
)
def test_a_csv_must_be_utf8_without_nul(verify: Verify, data: bytes) -> None:
    assert refused(verify, data, CSV) == "csv_encoding"


def test_a_multibyte_character_across_a_read_boundary_is_fine(verify: Verify) -> None:
    verify(b"x" * (1024 * 1024 - 1) + "é".encode() + b"\n", CSV)


@pytest.mark.parametrize(
    "frame",
    [
        b"\xff\xe8\x90\x00",  # reserved version
        b"\xff\xf9\x90\x00",  # reserved layer
        b"\xff\xfb\xf0\x00",  # bad bitrate
        b"\xff\xfb\x9c\x00",  # reserved sample rate
        b"\xff\xfd\x90\x00",  # layer II
        b"RIFF",
    ],
)
def test_an_mp3_must_start_with_a_layer_iii_frame_or_id3(verify: Verify, frame: bytes) -> None:
    assert refused(verify, frame + b"\x00" * 64, MP3) == "type_mismatch"


_CENTRAL, _END = b"PK\x01\x02", b"PK\x05\x06"


# ── PDF: active content, encryption signals, the worker's file ────────────────


def _pdf_with(key: str, value: str, *, on_page: bool = False) -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page(width=72, height=72)
        xref = page.xref if on_page else doc.pdf_catalog()
        doc.xref_set_key(xref, key, value)
        data: bytes = doc.tobytes()
        return data


def _pdf_embedded() -> bytes:
    with pymupdf.open() as doc:
        doc.new_page()
        doc.embfile_add("evil.exe", b"MZ" + b"\0" * 100)
        data: bytes = doc.tobytes()
        return data


def _pdf_attachment() -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.add_file_annot(pymupdf.Point(10, 10), b"MZ" + b"\0" * 100, "evil.exe")
        data: bytes = doc.tobytes()
        return data


_JS = _pdf_with("OpenAction", "<</S/JavaScript/JS(app.alert(1))>>")


@pytest.mark.parametrize(
    ("data", "code"),
    [
        pytest.param(_pdf_embedded(), "pdf_embedded", id="embedded file"),
        pytest.param(_pdf_attachment(), "pdf_embedded", id="file attachment"),
        pytest.param(_JS, "pdf_active", id="javascript"),
        pytest.param(
            _JS.replace(b"/S/JavaScript/JS(", b"/S/J#61vaScript/J#53("),
            "pdf_active",
            id="escaped names",
        ),
        pytest.param(
            _pdf_with("AA", "<</O<</JS(app.alert(1))>>>>", on_page=True), "pdf_active", id="JS"
        ),
        pytest.param(
            _pdf_with("OpenAction", "<</S/Launch/F(calc.exe)>>"), "pdf_active", id="launch"
        ),
    ],
)
def test_a_pdf_with_active_content_or_embedded_files_is_refused(
    verify: Verify, data: bytes, code: str
) -> None:
    assert refused(verify, data, PDF) == code


def test_page_text_that_names_javascript_is_not_active_content(verify: Verify) -> None:
    with pymupdf.open() as doc:
        doc.new_page().insert_text((10, 40), "/JavaScript /Launch /JS /EmbeddedFiles")
        data = doc.tobytes()
    assert verify(data, PDF) == FileFacts(pages=1)


class _StubPdf:
    """Only the attributes the encryption check reads, so each signal is tested alone."""

    is_pdf = True

    def __init__(self, *, needs_pass: bool, metadata: dict[str, str], trailer: str) -> None:
        self.needs_pass, self.metadata, self._trailer = needs_pass, metadata, trailer

    def xref_get_key(self, xref: int, key: str) -> tuple[str, str]:
        assert (xref, key) == (-1, "Encrypt")
        return (self._trailer, "5 0 R") if self._trailer != "null" else ("null", "null")


@pytest.mark.parametrize(
    "doc",
    [
        _StubPdf(needs_pass=True, metadata={}, trailer="null"),
        _StubPdf(needs_pass=False, metadata={"encryption": "AES 256"}, trailer="null"),
        _StubPdf(needs_pass=False, metadata={}, trailer="xref"),
    ],
)
def test_each_encryption_signal_alone_refuses(doc: _StubPdf) -> None:
    with pytest.raises(CorpusFileRejected) as caught:
        corpus_verify._pdf_facts(doc)  # type: ignore[arg-type]
    assert caught.value.code == "pdf_encrypted"


def test_a_missing_file_is_an_error_not_a_refusal(tmp_path: Path) -> None:
    with pytest.raises(OSError, match="missing") as caught:
        corpus_verify.check_pdf(str(tmp_path / "missing"))
    assert not isinstance(caught.value, CorpusFileRejected)


def test_an_image_of_another_format_is_a_type_mismatch(tmp_path: Path) -> None:
    path = tmp_path / "f"
    path.write_bytes(image_bytes("PNG"))
    with pytest.raises(CorpusFileRejected) as caught:
        corpus_verify.check_image(str(path), JPEG)
    assert caught.value.code == "type_mismatch"


@pytest.mark.parametrize(
    "tag",
    [b"ID3\x05\x00\x00\x00\x00\x00\x00", b"ID3\x04\x00\x00\x00\x00\x80\x00"],
    ids=["version", "size"],
)
def test_an_id3_header_must_be_well_formed(verify: Verify, tag: bytes) -> None:
    assert refused(verify, tag + _MP3_FRAME, MP3) == "type_mismatch"


class _DanglingPdf:
    """A document whose object 2 MuPDF cannot load, read from ``name`` as a real one is."""

    def __init__(self, name: Path, failure: BaseException) -> None:
        self.name, self._failure = str(name), failure

    def embfile_count(self) -> int:
        return 0

    def pdf_trailer(self, compressed: bool) -> str:
        return "<</Root 1 0 R>>"

    def xref_length(self) -> int:
        return 3

    def xref_object(self, xref: int, compressed: bool) -> str:
        if xref == 2:
            raise self._failure
        return "<</Type/Catalog>>"


def test_an_object_mupdf_cannot_load_is_skipped_for_the_raw_scan(tmp_path: Path) -> None:
    doc = _DanglingPdf(
        tmp_path / "f.pdf", RuntimeError("code=7: cannot find object in xref (2 0 R)")
    )
    corpus_verify._check_active_content(doc)  # type: ignore[arg-type]


def test_memory_while_reading_an_object_is_not_a_refusal(tmp_path: Path) -> None:
    doc = _DanglingPdf(tmp_path / "unused", MemoryError())
    with pytest.raises(MemoryError):
        corpus_verify._check_active_content(doc)  # type: ignore[arg-type]


def test_names_that_only_start_like_active_ones_are_accepted(verify: Verify) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    for key in ("JSON", "Launcher", "JavaScripts", "EmbeddedFilesIndex", "FileAttachments"):
        doc.xref_set_key(page.xref, key, "1")
    data: bytes = doc.tobytes()
    assert b"/Launcher" in data
    assert verify(data, "application/pdf") == FileFacts(pages=1)


class _StubDoc:
    """A loadable document whose trailer and embedded-file count a test chooses."""

    name = "unused.pdf"

    def __init__(self, *, trailer: str = "<</Root 1 0 R>>", embedded: int = 0) -> None:
        self._trailer, self._embedded = trailer, embedded

    def embfile_count(self) -> int:
        return self._embedded

    def pdf_trailer(self, compressed: bool) -> str:
        return self._trailer

    def xref_length(self) -> int:
        return 2

    def xref_object(self, xref: int, compressed: bool) -> str:
        return "<</Type/Catalog>>"


@pytest.mark.parametrize(
    ("doc", "code"),
    [
        (_StubDoc(trailer="<</Root 1 0 R/X<</S/JavaScript/JS(1)>>>>"), "pdf_active"),
        (_StubDoc(embedded=1), "pdf_embedded"),
    ],
    ids=["trailer", "embedded count"],
)
def test_the_trailer_and_the_embedded_count_are_judged(doc: _StubDoc, code: str) -> None:
    with pytest.raises(CorpusFileRejected) as caught:
        corpus_verify._check_active_content(doc)  # type: ignore[arg-type]
    assert caught.value.code == code


# ── Re-review: the raw PDF scan, more names ─────────────────────────────────


def _raw_pdf(objs: dict[int, bytes], *, xref: dict[int, object] | None = None) -> bytes:
    """A classic-xref PDF; ``xref`` overrides entries (an offset, or ``"free"``)."""
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for n in sorted(objs):
        offsets[n] = len(out)
        out += b"%d 0 obj\n" % n + objs[n] + b"\nendobj\n"
    size = max(objs) + 1
    overrides = xref or {}
    at = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % size
    for n in range(1, size):
        value = overrides.get(n, offsets.get(n))
        out += b"0000000000 65535 f \n" if value in (None, "free") else b"%010d 00000 n \n" % value
    out += b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (size, at)
    return bytes(out)


def _xref_stream_pdf(objs: dict[int, bytes], entries: dict[int, tuple[int, int, int]]) -> bytes:
    """A PDF with a cross-reference stream, so objects can be sent into object streams."""
    out = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n")
    offsets: dict[int, int] = {}
    for n in sorted(objs):
        offsets[n] = len(out)
        out += b"%d 0 obj\n" % n + objs[n] + b"\nendobj\n"
    size = max(list(objs) + list(entries)) + 2
    last = size - 1
    at = len(out)
    rows = [struct.pack(">BIH", 0, 0, 65535)]
    for n in range(1, size):
        if n in entries:
            row = entries[n]
        elif n == last:
            row = (1, at, 0)
        elif n in offsets:
            row = (1, offsets[n], 0)
        else:
            row = (0, 0, 0)
        rows.append(struct.pack(">BIH", *row))
    table = b"".join(rows)
    out += b"%d 0 obj\n<</Type/XRef/Size %d/W[1 4 2]/Root 1 0 R/Length %d>>stream\n" % (
        last,
        size,
        len(table),
    )
    out += table + b"\nendstream\nendobj\nstartxref\n%d\n%%%%EOF\n" % at
    return bytes(out)


_PAGES = {
    2: b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
    3: b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R>>",
    4: b"<</Length 0>>stream\n\nendstream",
}


def _catalog(extra: bytes = b"") -> dict[int, bytes]:
    return {1: b"<</Type/Catalog/Pages 2 0 R" + extra + b">>", **_PAGES}


_JS_ESCAPED = b"<</S/Java#53cript/J#53(app.alert(1))>>"
_JS_PLAIN = b"<</S/JavaScript/JS(app.alert(1))>>"
_ONLY_6 = b"6 0 <<>>"
_BAD_STREAM_9 = b"<</Type/ObjStm/N 1/First 4/Length %d>>stream\n" % len(_ONLY_6) + _ONLY_6
_BAD_STREAM_9 += b"\nendstream"
_HIDDEN_10 = zlib.compress(b"5 0 " + _JS_PLAIN)
_STREAM_10 = b"<</Type/ObjStm/N 1/First 4/Filter/FlateDecode/Length %d>>stream\n" % len(_HIDDEN_10)
_STREAM_10 += _HIDDEN_10 + b"\nendstream"
_OPEN_5 = _catalog(b"/OpenAction 5 0 R")


@pytest.mark.parametrize(
    ("data", "code"),
    [
        pytest.param(
            _raw_pdf({**_OPEN_5, 5: _JS_ESCAPED}, xref={5: "free"}),
            "pdf_active",
            id="escaped names in a freed object",
        ),
        pytest.param(
            _xref_stream_pdf(
                {**_OPEN_5, 5: _JS_ESCAPED, 9: _BAD_STREAM_9}, {5: (2, 9, 3), 6: (2, 9, 0)}
            ),
            "pdf_active",
            id="escaped names, object sent to the wrong object stream",
        ),
        pytest.param(
            _xref_stream_pdf(
                {**_OPEN_5, 9: _BAD_STREAM_9, 10: _STREAM_10}, {5: (2, 9, 3), 6: (2, 9, 0)}
            ),
            "pdf_active",
            id="inside a compressed object stream nothing points to",
        ),
        pytest.param(
            _raw_pdf(_catalog(b"/AA<</WC<</S/SubmitForm/F<</FS/URL/F(http://x.example/)>>>>>>")),
            "pdf_active",
            id="submit form",
        ),
        pytest.param(
            _raw_pdf(_catalog(b"/OpenAction<</S/ImportData/F(x.fdf)>>")),
            "pdf_active",
            id="import data",
        ),
        pytest.param(
            _raw_pdf(
                {
                    **_catalog(),
                    3: b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
                    b"/Annots[<</Type/Annot/Subtype/RichMedia/Rect[0 0 10 10]>>]>>",
                }
            ),
            "pdf_active",
            id="rich media",
        ),
        pytest.param(
            _raw_pdf(
                {
                    **_catalog(b"/AcroForm<</Fields[]/XFA 5 0 R>>"),
                    5: b"<</Length 0>>stream\n\nendstream",
                }
            ),
            "pdf_active",
            id="xfa",
        ),
        pytest.param(
            _raw_pdf(
                {
                    **_catalog(b"/AF[5 0 R]"),
                    5: b"<</Type/Filespec/F(a.exe)/AFRelationship/Data/EF<</F 6 0 R>>>>",
                    6: b"<</Length 2>>stream\nMZ\nendstream",
                }
            ),
            "pdf_embedded",
            id="associated file",
        ),
        pytest.param(
            _raw_pdf(
                {
                    **_catalog(),
                    3: b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents 4 0 R"
                    b"/Annots[<</Type/Annot/Subtype/FileAttachment/Rect[0 0 9 9]/FS(a)>>]>>",
                }
            ),
            "pdf_embedded",
            id="file attachment annotation alone",
        ),
        pytest.param(
            _raw_pdf({**_catalog(), 5: b"<</Type/EmbeddedFile/Length 2>>stream\nMZ\nendstream"}),
            "pdf_embedded",
            id="embedded file stream alone",
        ),
        pytest.param(
            _raw_pdf(_catalog(b"/Names<</JavaScript<</Names[]>>>>")),
            "pdf_active",
            id="javascript name tree alone",
        ),
        pytest.param(
            _raw_pdf({**_catalog(), 9: b"<</Length 999>>stream\n/JavaScript\nendstream"}),
            "pdf_active",
            id="stream whose length does not fit is read as text",
        ),
        pytest.param(
            _raw_pdf(
                {
                    **_catalog(),
                    9: b"<</Type/ObjStm/N 1/First 4/Filter/ASCIIHexDecode/Length 4>>stream\n"
                    b"3e3e\nendstream",
                }
            ),
            "pdf_too_complex",
            id="object stream with a filter not undone",
        ),
    ],
)
def test_names_a_viewer_could_still_reach_are_refused(
    verify: Verify, data: bytes, code: str
) -> None:
    assert refused(verify, data, PDF) == code


def test_links_stay_allowed(verify: Verify) -> None:
    data = _raw_pdf(_catalog(b"/OpenAction<</S/URI/URI(https://www.cambridgeinternational.org/)>>"))
    assert verify(data, PDF) == FileFacts(pages=1)


def test_an_object_stream_inflating_past_the_cap_is_too_complex(verify: Verify) -> None:
    bomb = zlib.compress(b" " * (4 * 1024 * 1024))
    stream = b"<</Type/ObjStm/N 0/First 0/Filter/FlateDecode/Length %d>>stream\n" % len(bomb)
    data = _raw_pdf({**_catalog(), 9: stream + bomb + b"\nendstream"})
    assert len(data) * 4 < 4 * 1024 * 1024
    assert refused(verify, data, PDF) == "pdf_too_complex"


def test_names_inside_other_stream_bodies_are_not_judged(verify: Verify) -> None:
    content = b"BT /F1 12 Tf (/JavaScript /Launch /EF /XFA) Tj ET"
    page = b"<</Length %d>>stream\n" % len(content) + content + b"\nendstream"
    assert verify(_raw_pdf({**_catalog(), 4: page}), PDF) == FileFacts(pages=1)


def test_a_name_split_across_inflated_pieces_is_found(verify: Verify) -> None:
    hidden = b" " * (1024 * 1024 - 5) + b"/JavaScript " + b" " * 100
    packed = zlib.compress(hidden)
    stream = b"<</Type/ObjStm/N 0/First 0/Filter/FlateDecode/Length %d>>stream\n" % len(packed)
    noise = random.Random(1).randbytes(400_000)
    image = b"<</Length %d>>stream\n" % len(noise) + noise + b"\nendstream"
    data = _raw_pdf({**_catalog(), 8: image, 9: stream + packed + b"\nendstream"})
    assert refused(verify, data, PDF) == "pdf_active"


@pytest.mark.parametrize(
    ("hidden", "code"),
    [
        (_JS_PLAIN, "pdf_active"),
        (b"<</Type/Filespec/F(a.exe)/EF<</F 6 0 R>>>>", "pdf_embedded"),
    ],
    ids=["javascript", "embedded file"],
)
def test_the_loaded_objects_are_judged_where_the_raw_scan_cannot_find_a_stream_end(
    verify: Verify, hidden: bytes, code: str
) -> None:
    """An object stream whose indirect ``/Length`` the raw scan will not trust: MuPDF still
    loads the object inside it, and the object check refuses it."""
    packed = zlib.compress(b"5 0 " + hidden)
    decoys = b" ".join(b"11 0 obj %d endobj" % n for n in range(1, 7))
    data = _xref_stream_pdf(
        {
            **_OPEN_5,
            7: b"<</Length %d>>stream\n" % len(decoys) + decoys + b"\nendstream",
            9: b"<</Type/ObjStm/N 1/First 4/Filter/FlateDecode/Length 11 0 R>>stream\n"
            + packed
            + b"\nendstream",
            11: b"%d" % len(packed),
        },
        {5: (2, 9, 0)},
    )
    assert b"JavaScript" not in data and b"/EF" not in data
    assert refused(verify, data, PDF) == code


# ── Round 3: bounded scans, indirect filters ────────────────────────────────


def _seconds(call: Callable[[], object]) -> float:
    started = time.monotonic()
    with contextlib.suppress(CorpusFileRejected):
        call()
    return time.monotonic() - started


def _junk_pdf(
    junk: bytes, stream_dictionary: bytes = b"<</Length 4>>", body: bytes = b"1 0 "
) -> bytes:
    """Junk between objects, then a stream: what the raw scan reads as text and dictionary."""
    out = bytearray(b"%PDF-1.7\n")
    offsets = []
    for n, obj in enumerate(
        [
            b"<</Type/Catalog/Pages 2 0 R>>",
            b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
            b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]>>",
        ],
        1,
    ):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % n + obj + b"\nendobj\n"
    out += junk
    offsets.append(len(out))
    out += b"4 0 obj\n" + stream_dictionary + b"stream\n" + body + b"\nendstream\nendobj\n"
    at = len(out)
    out += b"xref\n0 5\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<</Size 5/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % at
    return bytes(out)


_TWO_MB = 2 * 1024 * 1024


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(
            _junk_pdf(b"/Filter[" * (_TWO_MB // 8), b"<</Type/ObjStm/N 0/First 4/Length 4>>"),
            id="unclosed filter arrays",
        ),
        pytest.param(
            _junk_pdf(b"", b"<<" + b"/Filter[" * (_TWO_MB // 8) + b"/Type/ObjStm/Length 4>>"),
            id="unclosed filter arrays inside one dictionary",
        ),
        pytest.param(
            _junk_pdf(b"/DecodeParms[" * (_TWO_MB // 13), b"<</Type/ObjStm/First 4/Length 4>>"),
            id="unclosed parameter arrays",
        ),
        pytest.param(
            _junk_pdf(
                b"",
                b"<<" + b"".join(b"/Length %d" % n for n in range(1, 120_000)) + b">>",
                b" " * _TWO_MB,
            ),
            id="many lengths over a run of spaces",
        ),
        pytest.param(
            _junk_pdf(
                b"".join(b"9 0 obj %d endobj\n" % n for n in range(100_000))
                + b"".join(
                    b"%d 0 obj<</Length 9 0 R>>stream\nx\nendstream endobj\n" % (n + 10)
                    for n in range(10_000)
                ),
            ),
            id="one length object defined many times",
        ),
        pytest.param(_junk_pdf(b"/a" + b"#4" * (_TWO_MB // 2)), id="one long escaped name"),
        pytest.param(_junk_pdf(b"1 " * (_TWO_MB // 2)), id="numbers"),
        pytest.param(_junk_pdf(b"stream\n" * (_TWO_MB // 7)), id="streams that never end"),
    ],
)
def test_crafted_text_is_checked_in_linear_time(data: bytes, tmp_path: Path) -> None:
    path = tmp_path / "f.pdf"
    path.write_bytes(data)
    assert len(data) >= _TWO_MB * 0.9
    # Relative to plain text of the same size on the same machine, so a busy CI runner can't fail
    # it: linear work stays within a small multiple, a quadratic scan of 2 MiB takes minutes.
    plain = tmp_path / "plain.pdf"
    plain.write_bytes(_junk_pdf(b" " * len(data)))
    baseline = min(_seconds(lambda: corpus_verify._judge_raw(plain)) for _ in range(2))
    crafted = min(_seconds(lambda: corpus_verify._judge_raw(path)) for _ in range(2))
    assert crafted < 20 * baseline + 2.0


_HIDDEN_JS = b"5 0 " + _JS_PLAIN


def _hidden_object_stream(dictionary: bytes, body: bytes, **extra: bytes) -> bytes:
    """An object stream nothing points to, so only the raw scan can read it."""
    objs = {**_catalog(), 10: dictionary + b"stream\n" + body + b"\nendstream"}
    objs.update({int(k[1:]): v for k, v in extra.items()})
    return _raw_pdf(objs)


_FLATE_JS = zlib.compress(_HIDDEN_JS)
_PREDICTED = zlib.compress(
    b"".join(b"\x00" + _HIDDEN_JS[i : i + 5].ljust(5) for i in range(0, len(_HIDDEN_JS), 5))
)


@pytest.mark.parametrize(
    ("data", "code"),
    [
        pytest.param(
            _hidden_object_stream(
                b"<</Type/ObjStm/N 1/First 4/Length %d>>" % len(_HIDDEN_JS), _HIDDEN_JS
            ),
            "pdf_active",
            id="unfiltered",
        ),
        pytest.param(
            _hidden_object_stream(
                b"<</Type/Obj#53tm/N 1/Fir#73t 4/Filter/Fl#61teDecode/Length %d>>" % len(_FLATE_JS),
                _FLATE_JS,
            ),
            "pdf_active",
            id="escaped dictionary names",
        ),
        pytest.param(
            _hidden_object_stream(
                b"<</Type/ObjStm/N 1/First 4/Filter/FlateDecode/Length 11 0 R>>",
                _FLATE_JS,
                o11=b"%d" % len(_FLATE_JS),
            ),
            "pdf_active",
            id="indirect length",
        ),
        pytest.param(
            _hidden_object_stream(
                b"<</Type/ObjStm/N 1/First 4/Filter/FlateDecode/Length %d>>" % (len(_FLATE_JS) - 3),
                _FLATE_JS,
            ),
            "pdf_too_complex",
            id="length that does not reach endstream",
        ),
        pytest.param(
            _hidden_object_stream(
                b"<</Type/ObjStm/N 1/First 4/Filter/FlateDecode/Filter/ASCIIHexDecode"
                b"/Length %d>>" % len(_FLATE_JS),
                _FLATE_JS,
            ),
            "pdf_too_complex",
            id="two filters",
        ),
        pytest.param(
            _hidden_object_stream(
                b"<</Type/ObjStm/N 1/First 4/Filter/FlateDecode"
                b"/DecodeParms<</Predictor 12/Columns 5>>/Length %d>>" % len(_PREDICTED),
                _PREDICTED,
            ),
            "pdf_too_complex",
            id="predictor",
        ),
        pytest.param(
            _hidden_object_stream(
                b"<</Type/ObjStm/N 1/First 4/Filter 11 0 R/Length %d>>" % len(_FLATE_JS),
                _FLATE_JS,
                o11=b"/FlateDecode",
            ),
            "pdf_too_complex",
            id="indirect filter",
        ),
        pytest.param(
            _hidden_object_stream(
                b"<</Type/ObjStm/N 1/First 4/Filter 11 0 R/Length %d>>" % len(_FLATE_JS),
                _FLATE_JS,
                o11=b"[/FlateDecode]",
            ),
            "pdf_too_complex",
            id="indirect filter array",
        ),
        pytest.param(
            _hidden_object_stream(
                b"<</Type/ObjStm/N 1/First 4/Filter/FlateDecode/DecodeParms 11 0 R"
                b"/Length %d>>" % len(_FLATE_JS),
                _FLATE_JS,
                o11=b"<</Predictor 1>>",
            ),
            "pdf_too_complex",
            id="indirect parameters",
        ),
        pytest.param(
            _hidden_object_stream(
                b"<</Type/ObjStm/N 1/First 4/Filter/FlateDecode/DecodeParms<<>>/DP<<>>"
                b"/Length %d>>" % len(_FLATE_JS),
                _FLATE_JS,
            ),
            "pdf_too_complex",
            id="two parameter entries",
        ),
        pytest.param(
            _hidden_object_stream(
                b"<</Type/ObjStm/N 1/First 4/Filter/FlateDecode"
                b"/DecodeParms<</Predictor 11 0 R>>/Length %d>>" % len(_FLATE_JS),
                _FLATE_JS,
                o11=b"12",
            ),
            "pdf_too_complex",
            id="indirect predictor",
        ),
        pytest.param(
            _hidden_object_stream(
                b"<</Type/ObjStm/N 1/First 4/Filter/Fl/Length %d>>" % len(_FLATE_JS), _FLATE_JS
            ),
            "pdf_active",
            id="abbreviated filter",
        ),
    ],
)
def test_hidden_object_streams_are_read_or_refused(verify: Verify, data: bytes, code: str) -> None:
    assert refused(verify, data, PDF) == code


def test_the_inflate_budget_is_four_times_the_file(verify: Verify) -> None:
    inflated = b" " * (1024 * 1024)
    packed = zlib.compress(inflated, 9)
    noise = b"%" + b"0" * (100 * 1024) + b"\n"  # a comment: makes the file ~100 KiB
    data = _hidden_object_stream(
        b"<</Type/ObjStm/N 0/First 0/Filter/FlateDecode/Length %d>>" % len(packed),
        packed,
        o12=b"<<>>" + noise.replace(b"\n", b" "),
    )
    assert 4 * len(data) < len(inflated) < 40 * len(data)
    assert refused(verify, data, PDF) == "pdf_too_complex"


def test_noise_in_a_mis_sized_body_is_not_read_as_names(verify: Verify) -> None:
    noise = bytearray(random.Random(7).randbytes(2 * 1024 * 1024))
    noise[1_500_000:1_500_004] = b"/EF "  # past the plain start, no dictionary: noise
    noise = noise.replace(b"endstream", b"endstreaX")
    body = bytes(noise)
    image = b"<</Length %d>>stream\n" % (len(body) - 3) + body + b"\nendstream"
    assert verify(_raw_pdf({**_catalog(), 9: image}), PDF) == FileFacts(pages=1)


@pytest.mark.parametrize("offset", [5000, 200_000], ids=["plain start", "past it"])
def test_a_dictionary_in_a_mis_sized_body_is_still_refused(verify: Verify, offset: int) -> None:
    noise = random.Random(8).randbytes(offset).replace(b"endstream", b"endstreaX")
    body = noise + b"<</P(" + b"x" * 150 + b")/S/JavaScript/JS(x)>>" + b"\0" * 10
    image = b"<</Length %d>>stream\n" % (len(body) - 3) + body + b"\nendstream"
    assert refused(verify, _raw_pdf({**_catalog(), 9: image}), PDF) == "pdf_active"


def test_many_escaped_names_are_judged_without_decoding_each(tmp_path: Path) -> None:
    """Escapes are matched by the patterns, not decoded one by one.

    Timed against the same size of plain names, so machine load cancels out: decoding
    each escape in Python costs about 2.5x the plain scan, the patterns about 1.1x.
    The fastest of three runs of each keeps a single slow run from failing it.
    """
    escaped = tmp_path / "escaped.pdf"
    escaped.write_bytes(_junk_pdf(b"/A#41 " * (16 * 1024 * 1024 // 6)))
    plain = tmp_path / "plain.pdf"
    plain.write_bytes(_junk_pdf(b"/AAA  " * (16 * 1024 * 1024 // 6)))
    escaped_runs, plain_runs = [], []
    for _ in range(3):
        plain_runs.append(_seconds(lambda: corpus_verify._judge_raw(plain)))
        escaped_runs.append(_seconds(lambda: corpus_verify._judge_raw(escaped)))
    assert min(escaped_runs) < 1.8 * min(plain_runs) + 0.1


@pytest.mark.parametrize(
    "name",
    [
        b"/J#53",
        b"/#4aS",
        b"/#4AS",
        b"/Java#53cript",
        b"/#45#46",
        b"/Embedded#46iles",
        b"/#4c#61unch",
    ],
)
def test_every_escaped_spelling_of_a_refused_name_is_found(tmp_path: Path, name: bytes) -> None:
    path = tmp_path / "f.pdf"
    path.write_bytes(_junk_pdf(b"<</S" + name + b"(x)>>"))  # between objects: the raw scan only
    with pytest.raises(CorpusFileRejected) as caught:
        corpus_verify._judge_raw(path)
    assert caught.value.code in ("pdf_active", "pdf_embedded")


def test_an_escaped_delimiter_ends_no_name(tmp_path: Path) -> None:
    path = tmp_path / "f.pdf"
    path.write_bytes(_junk_pdf(b"<</X/JS#20/Y/EF#2F>>"))  # the names "JS " and "EF/"
    corpus_verify._judge_raw(path)


def test_a_bare_name_at_the_start_of_a_mis_sized_body_is_refused(verify: Verify) -> None:
    body = b"\x00" * 60_000 + b"/JS (x)"  # inside the plain start: every name counts
    image = b"<</Length %d>>stream\n" % (len(body) - 3) + body + b"\nendstream"
    assert refused(verify, _raw_pdf({**_catalog(), 9: image}), PDF) == "pdf_active"


def test_a_length_reaching_past_the_first_endstream_does_not_skip_what_follows(
    verify: Verify,
) -> None:
    """A /Length landing on a later endstream would skip a whole object; it is not trusted."""
    first = b"<</Length 999>>stream\nabc\nendstream"
    data = bytearray(
        _raw_pdf({**_catalog(), 9: first, 10: _JS_PLAIN, 11: b"<<>>stream\nx\nendstream"})
    )
    body_at = data.index(b"abc")
    last_end = data.rindex(b"\nendstream")
    data[data.index(b"999") : data.index(b"999") + 3] = b"%3d" % (last_end - body_at)
    fixed = bytes(data)
    # 10 is in the cross-reference table, so MuPDF reads it too; free it so only the scan can.
    start = fixed.index(b"xref\n")
    entry = start + len(b"xref\n0 12\n") + 20 * 10
    fixed = fixed[:entry] + b"0000000000 65535 f \n" + fixed[entry + 20 :]
    assert refused(verify, fixed, PDF) == "pdf_active"


def test_an_object_stream_whose_length_object_has_many_values_is_too_complex(
    tmp_path: Path,
) -> None:
    lengths = {n: b"%d" % (len(_FLATE_JS) + n - 11) for n in range(11, 16)}
    dictionary = b"<</Type/ObjStm/N 1/First 4/Filter/FlateDecode/Length 11 0 R>>"
    data = _hidden_object_stream(dictionary, _FLATE_JS, o11=b"%d" % len(_FLATE_JS))
    defined = b"".join(b"11 0 obj %s endobj\n" % v for v in lengths.values())
    path = tmp_path / "f.pdf"
    path.write_bytes(data.replace(b"xref\n", defined + b"xref\n", 1))  # four more values
    with pytest.raises(CorpusFileRejected) as caught:
        corpus_verify._judge_raw(path)
    assert caught.value.code == "pdf_too_complex"


def test_too_many_integer_objects_are_too_complex(tmp_path: Path) -> None:
    junk = b"".join(b"%d 0 obj 1 endobj\n" % (n + 100) for n in range(100_001))
    path = tmp_path / "f.pdf"
    path.write_bytes(_junk_pdf(junk, b"<</Length 9 0 R>>"))
    with pytest.raises(CorpusFileRejected) as caught:
        corpus_verify._judge_raw(path)
    assert caught.value.code == "pdf_too_complex"


def test_object_stream_marks_cut_off_by_a_string_are_too_complex(verify: Verify) -> None:
    dictionary = b"<</Type/ObjStm/N 1/First 4/Filter/FlateDecode/X(endobj)/Length %d>>"
    data = _hidden_object_stream(dictionary % len(_FLATE_JS), _FLATE_JS)
    assert refused(verify, data, PDF) == "pdf_too_complex"


def test_object_stream_marks_far_before_the_stream_are_too_complex(verify: Verify) -> None:
    pad = b"(" + b"x" * (1024 * 1024 + 10) + b")"
    dictionary = b"<</Type/ObjStm/N 1/First 4/Pad" + pad + b"/Filter/FlateDecode/Length %d>>"
    data = _hidden_object_stream(dictionary % len(_FLATE_JS), _FLATE_JS)
    assert refused(verify, data, PDF) == "pdf_too_complex"


def test_outlines_and_a_big_gap_before_a_stream_are_accepted(verify: Verify) -> None:
    outline = b"<</First 6 0 R/Last 6 0 R/Count 1>>"
    gap = b"%" + b"0" * (2 * 1024 * 1024) + b"\n"
    data = _raw_pdf(
        {**_catalog(b"/Outlines 5 0 R"), 5: outline, 6: b"<</Title(a)/Parent 5 0 R>>",
         7: b"<</Length 3>>stream\nabc\nendstream", 8: gap + b"<</Length 3>>stream\nxyz\nendstream"}
    )  # fmt: skip
    assert verify(data, PDF) == FileFacts(pages=1)


def test_a_truncated_object_stream_ends(tmp_path: Path) -> None:
    body = zlib.compress(b"5 0 " + random.Random(3).randbytes(200_000))[:-40]  # within budget
    path = tmp_path / "f.pdf"
    path.write_bytes(
        _junk_pdf(
            b"", b"<</Type/ObjStm/N 1/First 4/Filter/FlateDecode/Length %d>>" % len(body), body
        )
    )
    worker = threading.Thread(target=corpus_verify._judge_raw, args=(path,), daemon=True)
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), "the inflate loop never ended"


def test_a_dictionary_across_the_plain_start_is_found(verify: Verify) -> None:
    lead = b"\0" * (64 * 1024 - 5 - len(b"<</S"))
    body = lead + b"<</S/JavaScript/JS(x)>>"  # /JavaScript starts 5 bytes before 64 KiB
    assert body.index(b"/JavaScript") == 64 * 1024 - 5
    image = b"<</Length %d>>stream\n" % (len(body) - 3) + body + b"\nendstream"
    assert refused(verify, _raw_pdf({**_catalog(), 9: image}), PDF) == "pdf_active"


@pytest.mark.parametrize(
    "name",
    [b"/EmbeddedFiles", b"/EmbeddedFile", b"/FileAttachment", b"/EF", b"/JS", b"/JavaScript",
     b"/Launch", b"/XFA", b"/RichMedia", b"/SubmitForm", b"/ImportData"],
)  # fmt: skip
def test_every_refused_name_is_found_by_the_raw_scan(tmp_path: Path, name: bytes) -> None:
    path = tmp_path / "f.pdf"
    path.write_bytes(_junk_pdf(b"<</S" + name + b" 1>>"))  # between objects: the raw scan only
    with pytest.raises(CorpusFileRejected) as caught:
        corpus_verify._judge_raw(path)
    assert caught.value.code in ("pdf_active", "pdf_embedded")


@pytest.mark.parametrize(
    "name",
    ["/EmbeddedFiles", "/EmbeddedFile", "/FileAttachment", "/EF", "/JS", "/JavaScript",
     "/Launch", "/XFA", "/RichMedia", "/SubmitForm", "/ImportData"],
)  # fmt: skip
def test_every_refused_name_is_found_in_a_loaded_object(name: str) -> None:
    with pytest.raises(CorpusFileRejected) as caught:
        corpus_verify._judge_names(f"<</S{name} 1>>")
    assert caught.value.code in ("pdf_active", "pdf_embedded")
