"""What an uploaded corpus file must be before it becomes immutable.

A file is judged by its bytes, never by its name: they must carry the declared
type's signature and pass that type's bounds. Nothing is rendered, decoded to
pixels or extracted. PDFs and images are opened only in
:data:`~lemely.runtime.sandbox.EXTRACTION_WORKER`, by path.

A refusal is :class:`CorpusFileRejected`. Anything else (a
:class:`~lemely.runtime.sandbox.SandboxFailure`, ``OSError``, ``MemoryError``)
says nothing about the file, so the caller may retry.

ZIP files are not accepted (a bulk ZIP is unpacked in the browser and each file
uploaded on its own). Bytes that are a ZIP are refused whatever type was
declared: a ZIP signature at the start, or a real end record (one whose
central directory is where it says) in the last 64 KiB, as a reader finds an
archive appended to another file.

A PDF with embedded files (C2PA credentials too), scripts, launch, submit or
import actions, XFA or rich media is refused, which may refuse an unusual
official paper; links are allowed. Nothing in a PDF is run or extracted here.
"""

from __future__ import annotations

import codecs
import mmap
import os
import re
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, Final

from lemely.reference_admin.limits import (
    PDF_MAX_PAGES,
    PDF_MIN_PAGES,
)
from lemely.runtime import sandbox
from lemely.runtime.errors import LemelyError

if TYPE_CHECKING:
    from collections.abc import Mapping

    import pymupdf

__all__ = [
    "ALLOWED_TYPES",
    "REJECT_MESSAGES",
    "VERIFY_TIMEOUT_SECONDS",
    "ZIP",
    "CorpusFileRejected",
    "FileFacts",
    "verify_file",
]

PDF: Final = "application/pdf"
ZIP: Final = "application/zip"
PNG: Final = "image/png"
JPEG: Final = "image/jpeg"
CSV: Final = "text/csv"
MP3: Final = "audio/mpeg"
ALLOWED_TYPES: Final = frozenset({PDF, PNG, JPEG, CSV, MP3})

#: One check in the worker, counting any wait for the worker.
VERIFY_TIMEOUT_SECONDS: Final = 60.0

#: The worker's targets. Read at each call, so a test can point them elsewhere.
PDF_TARGET = "lemely.io.corpus_verify.check_pdf"
IMAGE_TARGET = "lemely.io.corpus_verify.check_image"

#: Every refusal code, and what the admin is told.
REJECT_MESSAGES: Final[Mapping[str, str]] = {
    "type_not_allowed": "This type of file cannot be stored.",
    "type_mismatch": "The file's content is not the type it was declared as.",
    "size_mismatch": "The uploaded file is not the declared size.",
    "hash_mismatch": "The uploaded file is not the one that was declared.",
    "pdf_encrypted": "The PDF is encrypted. Save it without a password.",
    "pdf_pages": f"A PDF must have {PDF_MIN_PAGES} to {PDF_MAX_PAGES} pages.",
    "pdf_unreadable": "The PDF cannot be read.",
    "pdf_embedded": "The PDF holds embedded files. Save it without attachments.",
    "pdf_active": "The PDF holds scripts, form submission, XFA or rich media.",
    "pdf_too_complex": "The PDF is too complex to check. Save it again as a plain PDF.",
    "image_too_large": "The image has too many pixels.",
    "image_unreadable": "The image cannot be read.",
    "csv_encoding": "A CSV must be UTF-8 text.",
    "zip_not_accepted": "ZIP files are not accepted. Unpack it and upload each file.",
}

_READ: Final = 1024 * 1024
#: A PDF reader accepts its header anywhere in the first KiB of a file.
_PDF_WINDOW: Final = 1024


class CorpusFileRejected(LemelyError):
    """The bytes are not an acceptable corpus file; ``code`` is a :data:`REJECT_MESSAGES` key."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class FileFacts:
    """What the check learned about the bytes."""

    pages: int | None


def verify_file(
    path: Path, *, content_type: str, timeout: float = VERIFY_TIMEOUT_SECONDS
) -> FileFacts:
    """Check the file at ``path`` as ``content_type``.

    Raises :class:`CorpusFileRejected` when the bytes are refused. ``timeout``
    bounds the worker's part.
    """
    if content_type == ZIP:
        raise CorpusFileRejected("zip_not_accepted")
    if content_type not in ALLOWED_TYPES:
        raise CorpusFileRejected("type_not_allowed")
    with path.open("rb") as file:
        head = file.read(_PDF_WINDOW + 5)
        if head.startswith(_ZIP_MAGICS) or _has_zip_end_record(file):
            raise CorpusFileRejected("zip_not_accepted")
        _check_signature(head, content_type)
        file.seek(0)
        if content_type == CSV:
            _check_csv(file)
    if content_type == PDF:
        return sandbox.EXTRACTION_WORKER.call(
            PDF_TARGET, str(path), timeout=timeout, result_type=FileFacts
        )
    if content_type in (PNG, JPEG):
        return sandbox.EXTRACTION_WORKER.call(
            IMAGE_TARGET, str(path), content_type, timeout=timeout, result_type=FileFacts
        )
    return FileFacts(pages=None)


# -- signatures ------------------------------------------------------------------


def _is_mp3(head: bytes) -> bool:
    if head[:3] == b"ID3":
        # A tag header: version 2.2-2.4, then a size of four 7-bit bytes.
        return len(head) >= 10 and head[3] in (2, 3, 4) and max(head[6:10]) < 0x80
    if len(head) < 4 or head[0] != 0xFF or head[1] & 0xE0 != 0xE0:
        return False
    version, layer = (head[1] >> 3) & 3, (head[1] >> 1) & 3
    bitrate, sample_rate = head[2] >> 4, (head[2] >> 2) & 3
    return version != 1 and layer == 1 and bitrate not in (0, 15) and sample_rate != 3


def _sniff(head: bytes) -> str | None:
    for magic, content_type in (
        (b"%PDF-", PDF),
        (b"\x89PNG\r\n\x1a\n", PNG),
        (b"\xff\xd8\xff", JPEG),
    ):
        if head.startswith(magic):
            return content_type
    return MP3 if _is_mp3(head) else None


#: Local header, end record, and the spanned-archive marker.
_ZIP_MAGICS: Final = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
_ZIP_END: Final = struct.Struct("<4s4H2LH")
_ZIP_END_MAGIC: Final = b"PK\x05\x06"
_ZIP_CENTRAL: Final = b"PK\x01\x02"
_ZIP64_LOCATOR: Final = b"PK\x06\x07"
_ZIP64_LOCATOR_SIZE: Final = 20
#: An end record sits in the last 22 bytes plus its comment (at most 64 KiB).
_ZIP_TAIL: Final = _ZIP_END.size + 0xFFFF


def _has_zip_end_record(file: BinaryIO) -> bool:
    """Whether the file's tail holds a real ZIP end record: its directory is where it says.

    ``PK`` signatures alone occur in compressed PDF streams; a record right after
    a central header (its directory size says where), or right after a ZIP64
    locator, does not happen by chance. An archive with no entries is caught by
    its signature at the start only: appended, it holds nothing.
    """
    size = file.seek(0, os.SEEK_END)
    tail_at = max(0, size - _ZIP_TAIL)
    file.seek(tail_at)
    tail = file.read()
    at = len(tail)
    while (at := tail.rfind(_ZIP_END_MAGIC, 0, at)) >= 0:
        if tail[max(0, at - _ZIP64_LOCATOR_SIZE) : at].startswith(_ZIP64_LOCATOR):
            return True
        if at + _ZIP_END.size > len(tail):
            continue
        length = _ZIP_END.unpack_from(tail, at)[5]
        if _central_at(file, tail_at + at - length):  # any disk: no reader is trusted to refuse
            return True
    return False


def _central_at(file: BinaryIO, offset: int) -> bool:
    if offset < 0:
        return False
    file.seek(offset)
    return file.read(len(_ZIP_CENTRAL)) == _ZIP_CENTRAL


def _check_signature(head: bytes, content_type: str) -> None:
    actual = _sniff(head)
    if content_type == CSV and head and actual is None:
        actual = CSV  # text has no signature of its own
    if actual != content_type:
        raise CorpusFileRejected("type_mismatch")
    # A reader finds ``%PDF-`` anywhere in the first KiB: in anything but a PDF, a polyglot.
    if content_type != PDF and b"%PDF-" in head:
        raise CorpusFileRejected("type_mismatch")


def _check_csv(file: BinaryIO) -> None:
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        while chunk := file.read(_READ):
            if b"\0" in chunk:
                raise CorpusFileRejected("csv_encoding")
            decoder.decode(chunk)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError as exc:
        raise CorpusFileRejected("csv_encoding") from exc


# -- in the worker ---------------------------------------------------------------


def _says_nothing_about_the_file(exc: BaseException) -> bool:
    """Whether ``exc``, or what caused it, is memory or I/O rather than a bad file."""
    seen: BaseException | None = exc
    for _ in range(8):
        if seen is None:
            return False
        if isinstance(seen, MemoryError) or sandbox._is_allocation_failure(seen):
            return True
        seen = seen.__cause__ or seen.__context__
    return False


def check_pdf(path: str) -> FileFacts:
    """The worker's PDF check: pre-scanned, not encrypted, 1-500 real pages, not rendered."""
    from lemely.io._scan_common import ScanRejectedError
    from lemely.io.pdf_canonical import open_checked_pdf

    data = Path(path).read_bytes()  # a missing file is an OSError, never a refusal
    try:
        # The sanctioned opener pre-scans object streams before MuPDF repairs anything.
        with open_checked_pdf(data) as doc:
            facts = _pdf_facts(doc)
    except CorpusFileRejected:
        raise
    except ScanRejectedError as exc:
        if exc.reason == _PAGE_CAP:
            code = "pdf_pages"
        elif exc.reason.startswith("objstm_"):
            # The pre-scan could not read an object stream: too complex to check.
            code = "pdf_too_complex"
        else:
            code = "pdf_unreadable"
        raise CorpusFileRejected(code) from exc
    except Exception as exc:
        if _says_nothing_about_the_file(exc):
            raise
        raise CorpusFileRejected("pdf_unreadable") from exc
    del data  # one copy in memory at a time: the raw scan reads the file again
    _judge_raw(Path(path))
    return facts


_PAGE_CAP: Final = "page_cap"


def _pdf_facts(doc: pymupdf.Document) -> FileFacts:
    from lemely.io.pdf_content_walk import _page_tree, _PageBound

    if not doc.is_pdf:
        raise CorpusFileRejected("pdf_unreadable")
    encrypted = doc.needs_pass or (doc.metadata or {}).get("encryption")
    if encrypted or doc.xref_get_key(-1, "Encrypt")[0] != "null":  # type: ignore[no-untyped-call]
        raise CorpusFileRejected("pdf_encrypted")
    # The real tree first: ``page_count`` may be whatever ``/Count`` claims.
    _page_tree(doc, bound=_PageBound(PDF_MAX_PAGES, REJECT_MESSAGES["pdf_pages"], _PAGE_CAP))
    pages = doc.page_count
    if not PDF_MIN_PAGES <= pages <= PDF_MAX_PAGES:
        raise CorpusFileRejected("pdf_pages")
    _check_active_content(doc)
    return FileFacts(pages=pages)


#: A PDF name ends at whitespace or a delimiter. MuPDF prints ``#``-escaped names
#: decoded (``/J#53`` as ``/JS``), so an escape cannot hide one.
_NAME_END: Final = r"(?=[\s()<>\[\]{}/%]|$)"
_EMBEDDED: Final = re.compile(rf"/(?:EmbeddedFiles?|FileAttachment|EF){_NAME_END}")
_ACTIVE: Final = re.compile(
    rf"/(?:JS|JavaScript|Launch|XFA|RichMedia|SubmitForm|ImportData){_NAME_END}"
)


def _check_active_content(doc: pymupdf.Document) -> None:
    """Refuse embedded files and anything a viewer would run: every object's dictionary.

    Stream contents (page text) are not read; a string that names one of these is
    refused too, which errs on the safe side. An object MuPDF cannot load (a
    dangling cross-reference, as some real exports have) is skipped here: the raw
    scan (:func:`_judge_raw`) reads every file's bytes as well.
    """
    if doc.embfile_count():
        raise CorpusFileRejected("pdf_embedded")
    _judge_names(doc.pdf_trailer(compressed=True))  # type: ignore[no-untyped-call]
    for xref in range(1, doc.xref_length()):  # type: ignore[no-untyped-call]
        try:
            text = doc.xref_object(xref, compressed=True)  # type: ignore[no-untyped-call]
        except Exception as exc:
            if _says_nothing_about_the_file(exc):
                raise
            continue
        _judge_names(text)


def _judge_names(text: str) -> None:
    if _EMBEDDED.search(text):
        raise CorpusFileRejected("pdf_embedded")
    if _ACTIVE.search(text):
        raise CorpusFileRejected("pdf_active")


_NAME_END_BYTES: Final = _NAME_END.encode("ascii")
#: Where a key's name has ended, loosely: matching more only refuses more.
_KEY_END: Final = rb"(?![A-Za-z0-9])"


def _escapable(*names: str) -> bytes:
    """A pattern for ``/name`` that also matches it with any of its bytes written ``#xx``.

    PDF lets a name spell any byte as ``#`` and two hex digits (``/Java#53cript``).
    Matching the escapes in the pattern, instead of decoding the file first, keeps the
    scan in the regex engine: no Python call per escape, no decoded copy.
    """

    def spelled(char: str) -> str:
        code = f"{ord(char):02x}"
        high, low = code[0], code[1]
        return f"(?:{re.escape(char)}|#{high}[{low.lower()}{low.upper()}])"

    return ("/(?:" + "|".join("".join(map(spelled, name)) for name in names) + ")").encode()


_EMBEDDED_BYTES: Final = re.compile(
    _escapable("EmbeddedFiles", "EmbeddedFile", "FileAttachment", "EF") + _NAME_END_BYTES
)
_ACTIVE_BYTES: Final = re.compile(
    _escapable("JS", "JavaScript", "Launch", "XFA", "RichMedia", "SubmitForm", "ImportData")
    + _NAME_END_BYTES
)
#: A name with an escape in it, bounded; only short captured values are decoded.
_ESCAPED_NAME: Final = re.compile(rb"/[^\s()<>\[\]{}/%#]{0,64}#[^\s()<>\[\]{}/%]{0,192}")
_ESCAPE: Final = re.compile(rb"#([0-9A-Fa-f]{2})")
#: The keyword that opens a stream body (``endstream`` has a letter before it).
_STREAM: Final = re.compile(rb"(?<![A-Za-z])stream(?:\r\n|\r|\n)")
_END_STREAM: Final = re.compile(rb"\s{0,64}endstream")
#: Every repetition below is bounded, so no pattern can be made to backtrack far.
_INTEGER_OBJECT: Final = re.compile(
    rb"(?<!\d)(\d{1,10})\s{1,64}(\d{1,5})\s{1,64}obj\s{0,64}(\d{1,10})\s{0,64}endobj"
)
_LENGTH: Final = re.compile(
    _escapable("Length") + rb"\s{1,64}(\d{1,10})(?:\s{1,64}(\d{1,5})\s{1,64}R)?"
)
#: ``/First`` with an integer: an object stream's (an outline's ``/First`` is a reference).
_OBJECT_STREAM: Final = re.compile(
    _escapable("ObjStm")
    + _KEY_END
    + b"|"
    + _escapable("First")
    + rb"\s{1,64}\d{1,10}(?![\d.]|\s{1,64}\d{1,5}\s{1,64}R)"
)
_FILTER: Final = re.compile(_escapable("Filter") + _KEY_END)
#: The only filter values read: one direct name, or an array of one.
_FILTER_NAME: Final = rb"(/(?:[A-Za-z0-9]|#[0-9A-Fa-f]{2}){1,64})(?![A-Za-z0-9#])"
_FILTER_VALUE: Final = re.compile(
    rb"\s{0,64}(?:\[\s{0,64}" + _FILTER_NAME + rb"\s{0,64}\]|" + _FILTER_NAME + b")"
)
_PARAMETERS: Final = re.compile(_escapable("DecodeParms", "DP") + _KEY_END)
_PARAMETERS_VALUE: Final = re.compile(rb"\s{0,64}(?:<<|\[|null(?![A-Za-z0-9]))")
_PREDICTOR: Final = re.compile(_escapable("Predictor") + _KEY_END)
_PREDICTOR_VALUE: Final = re.compile(rb"\s{0,64}(\d{1,10})(?![\d.]|\s{1,64}\d{1,5}\s{1,64}R)")
_FLATE: Final = (b"/FlateDecode", b"/Fl")
#: The most ``/Length`` values one stream may offer before it counts as unsized.
_MAX_LENGTHS: Final = 4
#: The most distinct ``N G obj <integer> endobj`` objects read for indirect lengths.
_MAX_INTEGER_OBJECTS: Final = 100_000
#: Object streams may inflate to this many times the file's size, in all.
_INFLATE_FACTOR: Final = 4
#: Longer than any refused name written with every byte escaped (14 x 3 + 1).
_NAME_OVERLAP: Final = 128
#: A name in a mis-sized body counts only with ``<<`` this close before it: noise
#: in an image is not a dictionary, and would otherwise match by chance.
_CONTEXT: Final = 256
#: The start of a mis-sized body searched for every name; past it, only names in
#: dictionaries count (random bytes would match one about every 200 MiB).
_UNSIZED_PLAIN: Final = 64 * 1024
#: The most of a stream's dictionary read; marks of an object stream before it refuse.
_MAX_DICTIONARY: Final = 1024 * 1024


def _too_complex() -> CorpusFileRejected:
    return CorpusFileRejected("pdf_too_complex")


def _judge_bytes(
    data: bytes | mmap.mmap, start: int = 0, end: int | None = None, *, context: bool = False
) -> None:
    """Refuse a refused name in ``data[start:end]``; with ``context``, only one in a dictionary."""
    stop = len(data) if end is None else end
    for pattern, code in ((_EMBEDDED_BYTES, "pdf_embedded"), (_ACTIVE_BYTES, "pdf_active")):
        for found in pattern.finditer(data, start, stop):
            if not context or b"<<" in data[max(start, found.start() - _CONTEXT) : found.start()]:
                raise CorpusFileRejected(code)


def _decoded(data: bytes) -> bytes:
    """``data`` with every ``#xx`` escape inside a name decoded."""
    return _ESCAPED_NAME.sub(lambda m: _ESCAPE.sub(lambda e: bytes([int(e[1], 16)]), m[0]), data)


def _judge_raw(path: Path) -> None:
    """The names searched in the file's own bytes, for what MuPDF did not load.

    A freed object, one its cross-reference sends to the wrong place, or an
    object stream nothing points to is still in the file, and a repairing
    viewer may find it. Everything outside stream bodies is searched, names
    decoded; object streams are inflated (bounded) and searched too. Other
    stream bodies (page text, images) are skipped only when their ``/Length``
    lands exactly on the first ``endstream``; otherwise they are searched up to
    it (past their first 64 KiB, for names inside a dictionary only). The file is
    mapped, never read whole or copied, and the patterns match ``#xx`` escapes
    themselves, so working memory and time do not grow with what is in it.
    """
    with path.open("rb") as file:
        if os.fstat(file.fileno()).st_size == 0:
            return
        with mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as data:
            _RawScan(data).run()


class _RawScan:
    def __init__(self, data: mmap.mmap) -> None:
        self.data = data
        self.budget = _INFLATE_FACTOR * len(data)
        self._integers: dict[tuple[int, int], set[int]] | None = None

    def run(self) -> None:
        data, at = self.data, 0
        while (found := _STREAM.search(data, at)) is not None:
            self.judge_text(at, found.end())
            dictionary, object_stream = self.dictionary(at, found.start())
            body_at = found.end()
            body_end = self.body_end(dictionary, body_at)
            if body_end is None:
                if object_stream:  # its length must be direct or an integer object
                    raise _too_complex()
                stop = data.find(b"endstream", body_at)
                body_end = len(data) if stop < 0 else stop
                plain_end = min(body_end, body_at + _UNSIZED_PLAIN)
                self.judge_text(body_at, plain_end)
                self.judge_text(max(body_at, plain_end - _NAME_OVERLAP), body_end, context=True)
            elif object_stream:
                self.object_stream(body_at, body_end, dictionary)
            at = body_end
        self.judge_text(at, len(data))

    def judge_text(self, start: int, end: int, *, context: bool = False) -> None:
        _judge_bytes(self.data, start, end, context=context)

    def dictionary(self, at: int, start: int) -> tuple[bytes, bool]:
        """The stream's dictionary (after the last ``endobj``), and whether it is an object stream.

        A string holding ``endobj`` could cut the dictionary short, and only its
        last :data:`_MAX_DICTIONARY` bytes are read, so an object stream's marks
        anywhere else since the last body refuse a stream that hides them.
        """
        cut = max(at, self.data.rfind(b"endobj", at, start), start - _MAX_DICTIONARY)
        dictionary = self.data[cut:start]
        object_stream = _OBJECT_STREAM.search(dictionary) is not None
        if not object_stream and _OBJECT_STREAM.search(self.data, at, cut):
            raise _too_complex()
        return dictionary, object_stream

    def integers(self, number: int, generation: int) -> set[int]:
        """The values of integer object ``number generation``; none if it has many."""
        if self._integers is None:
            found: dict[tuple[int, int], set[int]] = {}
            for m in _INTEGER_OBJECT.finditer(self.data):
                values = found.setdefault((int(m[1]), int(m[2])), set())
                if len(values) <= _MAX_LENGTHS:
                    values.add(int(m[3]))
                if len(found) > _MAX_INTEGER_OBJECTS:
                    raise _too_complex()
            self._integers = found
        # One kept past the limit, so :meth:`body_end` sees too many and gives up.
        return self._integers.get((number, generation), set())

    def body_end(self, dictionary: bytes, body_at: int) -> int | None:
        """Where the body ends by its ``/Length``, if that lands on the first ``endstream``."""
        candidates: set[int] = set()
        for length in _LENGTH.finditer(dictionary):
            if length[2] is None:
                candidates.add(int(length[1]))
            else:
                candidates |= self.integers(int(length[1]), int(length[2]))
            if len(candidates) > _MAX_LENGTHS:
                return None
        for size in candidates:
            end = body_at + size
            if (
                end <= len(self.data)
                and _END_STREAM.match(self.data, end)
                and self.data.find(b"endstream", body_at, end) < 0
            ):
                return end
        return None

    def object_stream(self, body_at: int, body_end: int, dictionary: bytes) -> None:
        """Read the body as stored, inflated, or not at all (``pdf_too_complex``)."""
        filters = list(_FILTER.finditer(dictionary))
        parameters = list(_PARAMETERS.finditer(dictionary))
        if len(filters) > 1 or len(parameters) > 1:
            raise _too_complex()
        if parameters and not _PARAMETERS_VALUE.match(dictionary, parameters[0].end()):
            raise _too_complex()
        for predictor in _PREDICTOR.finditer(dictionary):
            value = _PREDICTOR_VALUE.match(dictionary, predictor.end())
            if value is None or int(value[1]) > 1:
                raise _too_complex()
        if not filters:
            self.judge_text(body_at, body_end)
            return
        value = _FILTER_VALUE.match(dictionary, filters[0].end())
        if value is None or _decoded(value[1] or value[2]) not in _FLATE:
            raise _too_complex()
        self.inflate(body_at, body_end)

    def inflate(self, body_at: int, body_end: int) -> None:
        """Inflate in bounded pieces, searching each with an overlap; the shared budget caps it.

        Ends: every turn takes input or makes output, and output is capped.
        """
        inflater = zlib.decompressobj()
        at, pending, carry = body_at, b"", b""
        try:
            while not inflater.eof:
                if not pending and at < body_end:
                    pending = self.data[at : min(body_end, at + _READ)]
                    at += len(pending)
                before = len(pending)
                out = inflater.decompress(pending, _READ)
                pending = inflater.unconsumed_tail
                if not out and len(pending) == before:
                    return
                self.budget -= len(out)
                if self.budget < 0:
                    raise _too_complex()
                window = carry + out
                _judge_bytes(window)
                carry = window[-_NAME_OVERLAP:]
        except zlib.error:  # a damaged stream: what inflated is what a reader would see
            return


def check_image(path: str, content_type: str) -> FileFacts:
    """The worker's image check: the header only, under the scan pixel caps."""
    from PIL import Image

    from lemely.io.scan_limits import ScanTooLargeError, decode_pixel_cap, open_scan_image

    # Phone cameras write multi-picture JPEGs, which Pillow reports as MPO.
    formats = {PNG: {"PNG"}, JPEG: {"JPEG", "MPO"}}[content_type]
    with Path(path).open("rb") as file:
        try:
            with open_scan_image(file) as image:
                if image.format not in formats:
                    raise CorpusFileRejected("type_mismatch")
                if image.width * image.height > decode_pixel_cap(image.mode, image.format):
                    raise CorpusFileRejected("image_too_large")
        except CorpusFileRejected:
            raise
        except (Image.DecompressionBombError, ScanTooLargeError) as exc:
            raise CorpusFileRejected("image_too_large") from exc
        except Exception as exc:
            if _says_nothing_about_the_file(exc):
                raise
            raise CorpusFileRejected("image_unreadable") from exc
    return FileFacts(pages=None)
