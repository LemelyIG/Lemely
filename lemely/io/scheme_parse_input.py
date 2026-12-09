"""The page text and images the fin4 scheme request sends, prepared in the extraction worker.

The measured fin4 request (haiku-iter, 2026-12) is not a native PDF block. It is one ordered
set of pages: for each page the Poppler ``pdftotext -layout`` text, then a greyscale PNG whose
long edge is 1,275 px. :func:`load_fin4_pages` reproduces that material from an untrusted
mark-scheme PDF without opening the file in the web process:

* the parent reads the bytes (refusing a file over :data:`FIN4_MAX_PDF_BYTES`) and calls
  :func:`render_fin4_pages` in :data:`~lemely.runtime.sandbox.EXTRACTION_WORKER`, within the
  request's remaining time (the wait for a busy worker counts against it);
* the child takes MuPDF's pages-only rewrite
  (:func:`~lemely.io.pdf_canonical.canonical_pdf_bytes`, which runs the whole-document check
  first and so refuses a document over :data:`FIN4_MAX_PAGES` pages, never drops one), re-checks it
  for pdfium, runs Poppler over it with a time and output bound, and renders every page at the
  fixed long edge. No scan policy lowers the resolution, so a page is never rendered smaller
  than measured.

The text comes from Poppler because the measurement did. pdfium's own text stands in only when
Poppler splits the document into a different number of pages, as the measuring harness did; a
machine without ``pdftotext`` fails closed, so the input is never silently another one. The
runtime image installs ``poppler-utils`` for this.

Every failure reaches the caller as :class:`~lemely.io.scheme_parse.SchemeReadFailedError`,
whose text a user may see; the reason is only in the ``scheme_input_failed`` log line, with no
file content.
"""

from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import NoReturn

import pypdfium2 as pdfium
import structlog

from lemely.io._scan_common import ScanRejectedError, looks_like_pdf
from lemely.io.pdf_canonical import canonical_pdf_bytes, check_pdf_content_bytes
from lemely.io.scheme_parse import SchemeReadFailedError
from lemely.io.scheme_parse_post import printed_maximum_from_text
from lemely.runtime import sandbox
from lemely.runtime.errors import LemelyError

__all__ = [
    "FIN4_INPUT_VERSION",
    "FIN4_LONG_EDGE_PX",
    "FIN4_MAX_PAGES",
    "FIN4_MAX_PDF_BYTES",
    "FIN4_RENDER_TARGET",
    "Fin4Input",
    "Fin4InputRefused",
    "Fin4Page",
    "load_fin4_pages",
    "render_fin4_pages",
]

log = structlog.get_logger(__name__)

#: Version of the input recipe (Poppler layout text, greyscale PNG at the long edge below). It
#: joins the fin4 cache key: any change to what the model reads is a new version.
FIN4_INPUT_VERSION = "pages-v1"
#: The long edge, in pixels, of every rendered page (the measured recipe).
FIN4_LONG_EDGE_PX = 1275
#: The most pages a mark scheme may have. Of 857 reachable schemes the median has 8 pages, the
#: longest Cambridge one 20 and the longest of all (a Pearson 4MA1 scheme) 33, so 66 is twice the
#: longest seen. A scheme over it is refused, never trimmed, and the token and cost bounds of the
#: request remain the real limit. Uploads keep their own, lower, scan cap.
FIN4_MAX_PAGES = 66
#: The largest PDF the parent will hand to the worker. Uploads are bounded by their routes;
#: this stops a stored or CLI file from crossing the pipe unchecked.
FIN4_MAX_PDF_BYTES = 25_000_000
#: The layout text of the whole document. Real schemes are a few KiB a page.
FIN4_MAX_TEXT_BYTES = 4_000_000
#: The rendered PNGs of the whole document, which the request sends base64-encoded.
FIN4_MAX_IMAGE_BYTES = 24_000_000
#: The longest the layout tool may run, inside whatever the call has left.
FIN4_LAYOUT_SECONDS = 60.0
#: The pages whose text is read for the printed ``Maximum Mark``.
_COVER_PAGES = 2
#: The worker's name for :func:`render_fin4_pages`. Read at each call, so a test can point it
#: at a stand-in.
FIN4_RENDER_TARGET = "lemely.io.scheme_parse_input.render_fin4_pages"

#: Poppler, as the measuring harness ran it (``render_pdf.py``). The input file and ``-`` (text
#: to stdout) follow.
_PDFTOTEXT_ARGV = ("pdftotext", "-layout", "-enc", "UTF-8")


class Fin4InputRefused(LemelyError):
    """The input could not be prepared safely; ``str()`` is the reason code.

    Raised in the worker and pickled across its pipe, so it takes one argument, the reason, and
    keeps it as ``args``.
    """


@dataclass(frozen=True)
class Fin4Page:
    """One mark-scheme page: its 1-based number, layout text and greyscale PNG."""

    number: int
    text: str
    png: bytes


@dataclass(frozen=True)
class Fin4Input:
    """The ordered pages of one scheme, and its printed maximum mark when trustworthy.

    ``printed_maximum`` is ``None`` when the cover text has no ``Maximum Mark`` or two that
    differ.
    """

    pages: tuple[Fin4Page, ...]
    printed_maximum: int | None

    def __post_init__(self) -> None:
        """Refuse an empty input, or pages that are not numbered 1..n in order."""
        if not self.pages or [p.number for p in self.pages] != list(range(1, len(self.pages) + 1)):
            raise ValueError("pages must be numbered 1..n in order, with at least one")


# ------------------------------------------------------------------ the worker


def _poppler_pages(canonical: bytes, timeout: float) -> list[str]:
    """Poppler's layout text of ``canonical``, one string per page.

    Time-bounded (the process is killed past ``timeout``) and output-bounded (killed past
    :data:`FIN4_MAX_TEXT_BYTES`); the child's own memory limit applies to it too.
    """
    argv0 = shutil.which(_PDFTOTEXT_ARGV[0])
    if argv0 is None:
        raise Fin4InputRefused("pdftotext_missing")
    cap = FIN4_MAX_TEXT_BYTES
    with tempfile.TemporaryDirectory(prefix="lemely-fin4-") as tmp:
        source = Path(tmp) / "scheme.pdf"
        source.write_bytes(canonical)
        proc = subprocess.Popen(  # noqa: S603 -- fixed argv, our own temp file
            [argv0, *_PDFTOTEXT_ARGV[1:], str(source), "-"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        timed_out = threading.Event()

        def expire() -> None:
            timed_out.set()
            proc.kill()

        timer = threading.Timer(max(timeout, 0.0), expire)
        timer.start()
        try:
            stdout = proc.stdout
            if stdout is None:  # PIPE was asked for
                raise Fin4InputRefused("pdftotext_failed")
            raw = stdout.read(cap + 1)
            if len(raw) > cap:
                proc.kill()
                raise Fin4InputRefused("text_cap")
            proc.wait()
        finally:
            timer.cancel()
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()
        if timed_out.is_set():
            raise Fin4InputRefused("pdftotext_timeout")
        if proc.returncode != 0:
            raise Fin4InputRefused("pdftotext_failed")
    pages = raw.decode("utf-8", errors="replace").split("\f")
    if pages and not pages[-1].strip():
        pages = pages[:-1]
    return pages


def _pdfium_pages(pdf: pdfium.PdfDocument) -> list[str]:
    """The text pdfium reads, one string per page: the stand-in when Poppler counts differently."""
    texts: list[str] = []
    for index in range(len(pdf)):
        page = pdf[index]
        try:
            textpage = page.get_textpage()
            try:
                texts.append(str(textpage.get_text_range()))
            finally:
                textpage.close()
        finally:
            page.close()
    return texts


def _render_page_png(pdf: pdfium.PdfDocument, index: int) -> bytes:
    """Page ``index`` as a greyscale PNG whose long edge is :data:`FIN4_LONG_EDGE_PX`."""
    page = pdf[index]
    try:
        width_pt, height_pt = page.get_size()
        if not (width_pt > 0 and height_pt > 0):
            raise Fin4InputRefused("bad_page_size")
        bitmap = page.render(scale=FIN4_LONG_EDGE_PX / max(width_pt, height_pt))
        try:
            image = bitmap.to_pil().convert("L")
        finally:
            bitmap.close()
    finally:
        page.close()
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def render_fin4_pages(data: bytes, budget_seconds: float) -> Fin4Input:
    """The worker's target: the ordered pages of the scheme PDF ``data``.

    ``budget_seconds`` bounds the layout tool. Raises :class:`Fin4InputRefused` (or the checks'
    own :class:`~lemely.io._scan_common.ScanRejectedError`) for a file that is not a PDF, is
    refused by the whole-document check, has no pages, or exceeds a text or image bound.
    """
    if not looks_like_pdf(data):
        raise Fin4InputRefused("not_pdf")
    started = time.monotonic()
    try:
        canonical = canonical_pdf_bytes(data, max_pages=FIN4_MAX_PAGES)
    except ValueError as exc:  # a PDF with no pages
        raise Fin4InputRefused("no_pages") from exc
    try:
        pdf = pdfium.PdfDocument(canonical)
    except pdfium.PdfiumError as exc:
        raise Fin4InputRefused("unreadable") from exc
    try:
        count = len(pdf)
        if count < 1:
            raise Fin4InputRefused("no_pages")
        check_pdf_content_bytes(canonical, pdfium_pages=count, max_pages=FIN4_MAX_PAGES)
        remaining = budget_seconds - (time.monotonic() - started)
        texts = _poppler_pages(canonical, min(FIN4_LAYOUT_SECONDS, remaining))
        if len(texts) != count:
            texts = _pdfium_pages(pdf)
        if len(texts) != count:
            raise Fin4InputRefused("text_page_mismatch")
        pages: list[Fin4Page] = []
        image_bytes = 0
        for index in range(count):
            png = _render_page_png(pdf, index)
            image_bytes += len(png)
            if image_bytes > FIN4_MAX_IMAGE_BYTES:
                raise Fin4InputRefused("image_cap")
            pages.append(Fin4Page(number=index + 1, text=texts[index], png=png))
    finally:
        pdf.close()
    cover = "\n".join(page.text for page in pages[:_COVER_PAGES])
    return Fin4Input(pages=tuple(pages), printed_maximum=printed_maximum_from_text(cover))


# ------------------------------------------------------------------ the caller


def _refuse(reason: str, cause: BaseException | None = None, *, byte_size: int = 0) -> NoReturn:
    """Log ``reason`` (no file content) and raise the established read failure."""
    log.warning("scheme_input_failed", reason=reason, byte_size=byte_size)
    raise SchemeReadFailedError from cause


def _failure_reason(exc: BaseException) -> str:
    if isinstance(exc, sandbox.SandboxBusy):
        return "busy"
    if isinstance(exc, sandbox.SandboxFailure):
        return exc.reason
    if isinstance(exc, ScanRejectedError):
        return exc.reason
    return str(exc) or type(exc).__name__


def load_fin4_pages(pdf_path: Path, *, deadline: float) -> Fin4Input:
    """The ordered pages of the scheme at ``pdf_path``, prepared in the extraction worker.

    ``deadline`` is an absolute ``time.monotonic()`` value; the worker call (wait for the worker
    included) is cut at it, and a deadline already passed never reaches the worker. Raises
    :class:`~lemely.io.scheme_parse.SchemeReadFailedError` for every failure: a worker that is
    busy, timed out, out of memory or dead, a refused or unreadable file, or a missing layout
    tool. The reason is on the ``scheme_input_failed`` log line.
    """
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        _refuse("deadline")
    data = pdf_path.read_bytes()
    if len(data) > FIN4_MAX_PDF_BYTES:
        _refuse("pdf_bytes", byte_size=len(data))
    timeout = min(remaining, sandbox.sandbox_settings().extraction_timeout_seconds)
    try:
        return sandbox.EXTRACTION_WORKER.call(
            FIN4_RENDER_TARGET,
            data,
            timeout,
            timeout=timeout,
            result_type=Fin4Input,
            lock_timeout=None,
        )
    except (sandbox.SandboxFailure, Fin4InputRefused, ScanRejectedError) as exc:
        _refuse(_failure_reason(exc), exc, byte_size=len(data))
