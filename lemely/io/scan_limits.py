"""Bounds on scan geometry, checked before anything is rendered or decoded.

Spec 2026-09-26 §6 (#2). A scan's byte size bounds nothing: a PDF under 2 KB
can declare a 14,400 pt page (40,000 x 40,000 px at 200 DPI -- 4.8 GB of RGB)
and a PNG of a few hundred KB can declare tens of megapixels. Before this
module, `rasterise.py` rendered whatever the file declared, inside a 1 GiB
worker. The rule is a hybrid: up to :data:`MAX_PAGE_PX` a page is used as is;
between the target and :data:`MAX_DECODE_PX` it is downscaled to fit; beyond
that, or past :data:`MAX_SCAN_PAGES`, it is rejected with a
:class:`ScanTooLargeError` whose message names the limit. For a raster image
the reject boundary is per mode (#256, :func:`decode_pixel_cap`): colour keeps
:data:`MAX_DECODE_PX`, a bilevel or greyscale scan gets
:data:`MAX_DECODE_PX_GREY`. The same hybrid applies to the whole scan: pages
summing past :data:`MAX_SCAN_TOTAL_PX` all render at one uniformly lower DPI,
rejected below :data:`MIN_EXTRACTION_DPI`.

Pure: pypdfium2, pymupdf and Pillow only, no I/O of its own. The web upload routes
call :func:`check_scan_bytes` on the uploaded body (headers and page sizes
only -- nothing is rendered) so the user gets a clear 422; `rasterise.py`
applies the same plans at extraction time as a second line of defence.

#262: this module is the public face of four others and re-exports every
name its callers import from it: :mod:`lemely.io._scan_common` (the limits,
messages, errors, page and image planners, and the image opener),
:mod:`lemely.io.pdf_prescan` (the raw-bytes pre-scan),
:mod:`lemely.io.pdf_content_walk` (the content walk of an opened PDF) and
:mod:`lemely.io.pdf_canonical` (the MuPDF openers and the canonical
rewrite). It owns :func:`check_scan_bytes`, the upload check.
"""

from __future__ import annotations

import io
import struct

# Kept as attributes of this module, which callers (and the tests' patches)
# have reached the readers through since before the split; pdfium is also
# used here, for the page count.
import pymupdf  # noqa: F401
import pypdfium2 as pdfium
from PIL import Image, ImageOps

from lemely.io._scan_common import (
    _CROP_PAGES_MESSAGE,  # noqa: F401
    _FLATE_FILTER_NAMES,  # noqa: F401
    _IGNORE_CAPPED_BOMB_WARNING,  # noqa: F401
    _IMAGE_TOO_LARGE_MESSAGE,  # noqa: F401
    _INFLATE_CHUNK,  # noqa: F401
    _MALFORMED_STRUCTURE_MESSAGE,  # noqa: F401
    _MAX_OBJECTS_PER_PAGE,  # noqa: F401
    _OBJECT_STREAM_ENCODING_MESSAGE,  # noqa: F401
    _OBJECT_STREAM_SEPARATOR_MESSAGE,  # noqa: F401
    _OBJECT_STREAM_UNREADABLE_MESSAGE,  # noqa: F401
    _OBJECT_STREAMS_MESSAGE,  # noqa: F401
    _ONE_BYTE_GREY_MODES,  # noqa: F401
    _PAGE_COUNT_UNREADABLE_MESSAGE,  # noqa: F401
    _PAGE_STRUCTURE_MALFORMED_MESSAGE,  # noqa: F401
    _PAGE_TREE_TOO_COMPLEX_MESSAGE,  # noqa: F401
    _PAGE_UNREADABLE_MESSAGE,  # noqa: F401
    _REDUCE_FACTORS,  # noqa: F401
    _SCAN_PAGES_MESSAGE,  # noqa: F401
    _STRUCTURE_TOO_COMPLEX_MESSAGE,  # noqa: F401
    _TOO_MANY_OBJECTS_MESSAGE,  # noqa: F401
    _TOO_MANY_PDF_OBJECTS_MESSAGE,  # noqa: F401
    _TWO_BYTE_GREY_MODES,  # noqa: F401
    _UNCHECKABLE_MESSAGE,  # noqa: F401
    _UNSUPPORTED_FILTER_MESSAGE,  # noqa: F401
    _UNSUPPORTED_IMAGE_MESSAGE,  # noqa: F401
    _WALK_FAILED_MESSAGE,  # noqa: F401
    _WHOLE_SCAN_MESSAGE,  # noqa: F401
    EXTRACTION_DPI,
    GREY_CEILING_MODES,
    MAX_CROP_PAGES,
    MAX_DECODE_PX,
    MAX_DECODE_PX_GREY,
    MAX_DECODE_PX_WEBP,
    MAX_OBJECT_STREAM_BYTES,
    MAX_PAGE_CONTENT_BYTES,
    MAX_PAGE_PX,
    MAX_PDF_OBJECTS,
    MAX_PRESCAN_TOKENS,
    MAX_SCAN_CONTENT_BYTES,
    MAX_SCAN_PAGES,
    MAX_SCAN_TOTAL_PX,
    MIN_EXTRACTION_DPI,
    PDF_MAGIC,
    REFUSAL_REASONS,
    SCAN_IMAGE_FORMATS,
    PagePlan,
    ScanRejectedError,
    ScanTooLargeError,
    ScanUnsupportedEncodingError,
    ScanUnsupportedFormatError,
    _ignore_capped_bomb_warning,  # noqa: F401
    _pillow_claims,  # noqa: F401
    check_image_scan_pages,
    decode_pixel_cap,
    image_scan_page_count,
    looks_like_pdf,
    open_scan_image,
    plan_image,
    plan_page_dpi,
    plan_pdf_pages,
)
from lemely.io.pdf_canonical import (
    _pdfium_plan,
    canonical_pdf_bytes,
    check_pdf_content_bytes,
    open_checked_pdf,
)
from lemely.io.pdf_content_walk import (
    _CROP_PAGE_BOUND,  # noqa: F401
    _SCAN_PAGE_BOUND,  # noqa: F401
    _collection_refs,  # noqa: F401
    _ContentBudget,  # noqa: F401
    _page_tree,  # noqa: F401
    _PageBound,  # noqa: F401
    _PageTree,  # noqa: F401
    _PageWalk,  # noqa: F401
    _parent,  # noqa: F401
    _resources_refs,  # noqa: F401
    _walk_resource_graph,  # noqa: F401
    check_pdf_content,
    check_pdf_page_content,
    decoded_stream_size,
)
from lemely.io.pdf_prescan import (
    PrescannedPdf,
    check_object_stream_bytes,
    prescan_pdf,
)
from lemely.runtime import sandbox

__all__ = [
    "EXTRACTION_DPI",
    "GREY_CEILING_MODES",
    "MAX_AVATAR_PX",
    "MAX_CROP_PAGES",
    "MAX_DECODE_PX",
    "MAX_DECODE_PX_GREY",
    "MAX_DECODE_PX_WEBP",
    "MAX_OBJECT_STREAM_BYTES",
    "MAX_PAGE_CONTENT_BYTES",
    "MAX_PAGE_PX",
    "MAX_PDF_OBJECTS",
    "MAX_PRESCAN_TOKENS",
    "MAX_SCAN_CONTENT_BYTES",
    "MAX_SCAN_PAGES",
    "MAX_SCAN_TOTAL_PX",
    "MIN_EXTRACTION_DPI",
    "PDF_MAGIC",
    "REFUSAL_REASONS",
    "SCAN_IMAGE_FORMATS",
    "PagePlan",
    "PrescannedPdf",
    "ScanRejectedError",
    "ScanTooLargeError",
    "ScanUnsupportedEncodingError",
    "ScanUnsupportedFormatError",
    "canonical_pdf_bytes",
    "check_avatar_bytes",
    "check_image_scan_pages",
    "check_object_stream_bytes",
    "check_pdf_content",
    "check_pdf_content_bytes",
    "check_pdf_page_content",
    "check_scan_bytes",
    "decode_pixel_cap",
    "decoded_stream_size",
    "image_scan_page_count",
    "looks_like_pdf",
    "open_checked_pdf",
    "open_scan_image",
    "plan_image",
    "plan_page_dpi",
    "plan_pdf_pages",
    "prescan_pdf",
    "sanitise_avatar_bytes",
]


def check_scan_bytes(data: bytes) -> None:
    """The upload-time check: page sizes and image headers only, nothing rendered.

    Bytes that neither pypdfium2 nor Pillow can open are NOT rejected here --
    extraction fails on them later, exactly as it does today -- so the only
    422 this produces is a measured, over-limit geometry (or Pillow's
    decompression-bomb guard, which fires on the declared size before any
    pixel is decoded), or an image in a format outside
    :data:`SCAN_IMAGE_FORMATS` (#256 review: some decode while opening, so
    they are named from their first bytes, never opened; see
    :func:`open_scan_image`). A document pdfium opens but cannot size a page of
    (``plan_pdf_pages`` raising pypdfium2's own ``PdfiumError``) is not
    refused for that alone: extraction's planning refuses it before
    rendering anything, as it does today.

    And, for a PDF, the decoded size of each page's content streams (Task
    11b) -- read from the raw streams with a bounded inflate, never rendered
    -- which runs whenever MuPDF can open the file, whatever pdfium made of
    it (Task 9b: skipping it on a pdfium planning failure let a page tree
    too deep for pdfium through unmeasured, and the crop route renders with
    MuPDF). It is given pdfium's page count, and refuses a file the two
    readers count differently, or whose pages MuPDF counted but cannot
    read (:func:`check_pdf_content`).
    """
    if looks_like_pdf(data):
        # Task 9c review round 2: object streams first, from the raw bytes,
        # before either reader opens the file -- MuPDF's xref repair parses
        # them while opening, before any check. Once (final review, item 5):
        # the content check below is handed the scanned bytes.
        scanned = prescan_pdf(data)
        # Content, with pdfium's count, so a page only pdfium would render is
        # not left unmeasured (Task 9b). #274: and the optional-content
        # bounds extraction's rewrite would refuse, so such a file is a 422
        # now rather than a failed extraction.
        check_pdf_content_bytes(scanned, pdfium_pages=_pdfium_count(data), optional_content=True)
        # #286: then geometry, planned on the bytes extraction renders, MuPDF's
        # rewrite (`canonical_pdf_bytes`), never on the stored file. A page
        # object defined twice is the first definition to MuPDF and the last
        # to pdfium reading the raw bytes, so planning the raw bytes sized a
        # page nothing renders: it accepted a scan extraction then refused
        # (page_px), and refused one extraction would render.
        # The rewrite is handed the scanned bytes, so the pre-scan still runs once.
        _plan_rendered_pages(scanned)
        return
    try:
        # #256 review: allowlisted formats only, so no plugin decodes inside the open.
        with open_scan_image(io.BytesIO(data)) as opened:
            # #256: judged against its own mode's ceiling, from the header.
            # #304: every page, as extraction reads every page of a
            # multi-page TIFF: the page cap, each page's ceiling and their
            # pixels together, still from the headers.
            check_image_scan_pages(opened)
    except Image.DecompressionBombError as exc:
        raise ScanTooLargeError(
            "This scan's image is too large to process safely. Rescan at a lower resolution.",
            reason="image_px",
        ) from exc
    except ScanRejectedError:
        raise
    except Exception:
        return


def _pdfium_count(data: bytes) -> int | None:
    """Pdfium's page count for the raw bytes ``data``; ``None`` when it cannot open or count them.

    A count only: no page is sized (#286, :func:`_plan_rendered_pages` sizes
    the pages extraction renders). ``None``, not 0, when pdfium cannot open
    the bytes, as the upload counted before #286: a PDF cut off before its
    trailer is one pdfium cannot open and MuPDF repairs, and a 0 would
    refuse it as the readers disagreeing (#286 review). A failed allocation
    is raised, never read as "cannot open" (#292): it says nothing about
    the file.
    """
    try:
        pdf = pdfium.PdfDocument(data)
    except Exception as exc:
        _raise_memory_failure(exc)
        return None
    try:
        return len(pdf)
    except Exception as exc:
        _raise_memory_failure(exc)
        return None
    finally:
        pdf.close()


def _raise_memory_failure(exc: Exception) -> None:
    """Raise ``exc`` when it reports a failed allocation (#292), not a verdict on the file.

    pypdfium2 raises its own errors unwrapped, so ``exc`` itself is read.
    """
    if isinstance(exc, MemoryError) or sandbox._is_allocation_failure(exc):
        raise exc


def _plan_rendered_pages(scanned: PrescannedPdf) -> None:
    """Plan the pages extraction will render from ``scanned``, as extraction plans them.

    #286: the plan runs on MuPDF's rewrite (:func:`canonical_pdf_bytes`), the
    one input extraction hands pdfium, so the upload refuses exactly the
    geometry extraction refuses (``page_cap``, ``page_px``, ``scan_px``).
    The rewrite's own refusals are the content check's, which has run;
    one it raises here is a refusal all the same. Two outcomes are left to
    extraction, as before: a PDF neither reader finds a page in
    (``ValueError``), and one MuPDF cannot rewrite (``uncheckable``: a
    password-protected file, which the upload does not refuse). The raw
    bytes are then planned, as the upload planned every PDF before.
    """
    try:
        canonical = canonical_pdf_bytes(scanned)
    except ValueError:  # "the PDF has no pages"
        return
    except ScanRejectedError as exc:
        if exc.reason != "uncheckable":
            raise
        canonical = scanned.data
    _pdfium_plan(canonical)


#: #303: the most pixels an avatar may have, whatever its mode or format: the
#: page target (:data:`MAX_PAGE_PX`, 16 Mpx), far under the scan ceiling
#: (:data:`MAX_DECODE_PX`, 40 Mpx). A profile picture is shown a few hundred
#: pixels wide, and a 16 Mpx photo is what a phone camera writes. It is the
#: upper bound on the decode the avatar re-encode does, and is judged from the
#: header, before any pixel is decoded.
MAX_AVATAR_PX = MAX_PAGE_PX

#: What :func:`sanitise_avatar_bytes` passes to Pillow's ``save`` for each format.
#: Nothing metadata-shaped: ``exif``, ``xmp``, ``icc_profile`` and ``pnginfo``
#: are never passed, so none is written.
_AVATAR_SAVE_OPTIONS: dict[str, dict[str, object]] = {
    "PNG": {},
    "JPEG": {"quality": 90},
    "WEBP": {"quality": 90},
}

_EXIF_ORIENTATION = 0x0112


def check_avatar_bytes(data: bytes, image_format: str) -> None:
    """The avatar upload's check (#303): is ``data`` really a ``image_format`` image of sane size?

    ``image_format`` is the Pillow name the declared content type maps to
    (``"PNG"``, ``"JPEG"`` or ``"WEBP"``), never a client value. Runs in a
    sandbox worker (through :func:`sanitise_avatar_bytes`, the target
    :data:`~lemely.web.upload_utils.AVATAR_SANITISE_TARGET`), so
    a reader that blows up while opening the bytes takes down the child, not
    the web process. Nothing is decoded, and Pillow opens only the one
    plugin for ``image_format``: bytes another plugin would claim by their
    prefix (an ICO that wraps a PNG, a GIF, a JPEG sent as a PNG) raise
    :class:`ScanUnsupportedFormatError` without that plugin's opener, the
    step that decodes, ever running (see :func:`open_scan_image`). The size
    is judged from the header by :func:`plan_image`, the rule scans use, and
    then against the avatar's own, lower :data:`MAX_AVATAR_PX`.

    Raises :class:`ScanUnsupportedFormatError` for another format,
    :class:`ScanTooLargeError` past either pixel cap (Pillow's own bomb error
    included) and :class:`ScanRejectedError` for bytes that do not open or
    verify as an image.
    """
    try:
        with open_scan_image(io.BytesIO(data), formats=(image_format,)) as opened:
            plan_image(opened.width, opened.height, opened.mode, opened.format)
            if opened.width * opened.height > MAX_AVATAR_PX:
                raise ScanTooLargeError(
                    "This image is too large to use as a profile picture "
                    f"(limit {MAX_AVATAR_PX // 1_000_000} megapixels).",
                    reason="image_px",
                )
            opened.verify()
    except Image.DecompressionBombError as exc:
        raise ScanTooLargeError(
            "This image is too large to process safely.", reason="image_px"
        ) from exc
    except ScanRejectedError:
        raise
    except (OSError, ValueError, SyntaxError, EOFError) as exc:
        raise ScanRejectedError(
            "This upload is not a readable image.", reason="uncheckable"
        ) from exc


def sanitise_avatar_bytes(data: bytes, image_format: str) -> bytes:
    """The bytes of the avatar to store (#303): ``data`` re-encoded, carrying no metadata.

    A phone photo carries EXIF with the place it was taken (GPS), the camera
    and the time; PNG and WebP carry text, XMP and ICC chunks. Stored as
    uploaded, every viewer of the avatar could read them. This runs
    :func:`check_avatar_bytes` (format, both pixel caps, readable), then
    decodes the image in the sandbox worker, turns it upright by its EXIF
    orientation (the tag goes with the rest, so it must be applied first),
    copies its pixels into a fresh image that has nothing but pixels, and
    saves that in the same format. The decode is bounded by
    :data:`MAX_AVATAR_PX`, judged from the header before any pixel exists.
    Animated images keep their first frame. A palette image becomes RGB or
    RGBA, as the palette is part of what is rebuilt.

    Raises what :func:`check_avatar_bytes` raises, and
    :class:`ScanRejectedError` (reason ``"uncheckable"``) for an image whose
    pixels will not decode (a truncated file) or will not save.
    """
    check_avatar_bytes(data, image_format)
    try:
        with open_scan_image(io.BytesIO(data), formats=(image_format,)) as opened:
            opened.load()
            upright = _turned_upright(opened)
            if upright.mode == "P":
                upright = upright.convert("RGBA" if upright.has_transparency_data else "RGB")
            clean = Image.new(upright.mode, upright.size)
            clean.paste(upright)
        out = io.BytesIO()
        clean.save(out, format=image_format, **_AVATAR_SAVE_OPTIONS[image_format])
    except Image.DecompressionBombError as exc:
        raise ScanTooLargeError(
            "This image is too large to process safely.", reason="image_px"
        ) from exc
    except (OSError, ValueError, SyntaxError, EOFError) as exc:
        raise ScanRejectedError(
            "This upload is not a readable image.", reason="uncheckable"
        ) from exc
    return out.getvalue()


def _turned_upright(image: Image.Image) -> Image.Image:
    """``image`` turned by its EXIF orientation, or itself when it has none to apply.

    An EXIF block Pillow cannot parse is treated as having no orientation:
    it is dropped with the rest, and the picture is not refused for it.
    """
    try:
        orientation = image.getexif().get(_EXIF_ORIENTATION)
        if orientation not in range(2, 9):
            return image
        return ImageOps.exif_transpose(image) or image
    except (OSError, ValueError, SyntaxError, struct.error):
        return image
