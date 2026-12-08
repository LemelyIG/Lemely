"""An ``assemblePagesToPdf`` equivalent: one JPEG per page at its own pixel size, no clock bytes.

The web scanner (``web/src/lib/pdf/assemblePages.ts``) wraps each captured JPEG in a PDF page
whose size is the picture's pixel size. ``assemble_pdf`` writes the same shape by hand, so the
same JPEGs always give the same bytes (no dates, no ID). ``extract_jpegs`` is the inverse the
harness uses (plan F3): the embedded JPEG comes back byte-for-byte, never re-encoded.
"""

from __future__ import annotations

import io
import re
from typing import TYPE_CHECKING

import pymupdf
from PIL import Image, UnidentifiedImageError

if TYPE_CHECKING:
    from collections.abc import Sequence

MAX_SCAN_BYTES = 25 * 1024 * 1024
PDF_OVERHEAD = 1024  # header, catalogue, page tree and trailer, with room to spare
PDF_PER_PAGE = 512  # one page object, its image dictionary and its content stream
MAX_PAGE_PX = 16_000_000
MAX_DECODE_PX = 40_000_000
MAX_SCAN_PAGES = 40
_STREAM = re.compile(rb"/DCTDecode /Length (\d+) >>\nstream\n")


def _size_and_space(jpeg: bytes) -> tuple[int, int, str]:
    try:
        with Image.open(io.BytesIO(jpeg)) as im:
            if im.format != "JPEG":
                raise ValueError("page data must be a JPEG")
            space = {"L": "DeviceGray", "RGB": "DeviceRGB"}.get(im.mode)
            if space is None:
                raise ValueError(f"unsupported JPEG mode {im.mode}")
            return im.width, im.height, space
    except UnidentifiedImageError as exc:
        raise ValueError("page data must be a JPEG") from exc


def assemble_pdf(jpegs: Sequence[bytes]) -> bytes:
    """A PDF with one page per JPEG.

    Each page is ``width x height`` points for a picture of that many pixels.
    """
    if not jpegs:
        raise ValueError("a scan needs at least one page")
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []

    def add(body: bytes) -> None:
        offsets.append(len(out))
        out.extend(f"{len(offsets)} 0 obj\n".encode() + body + b"\nendobj\n")

    kids = " ".join(f"{3 + 3 * i} 0 R" for i in range(len(jpegs)))
    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(f"<< /Type /Pages /Kids [{kids}] /Count {len(jpegs)} >>".encode())
    for i, jpeg in enumerate(jpegs):
        w, h, space = _size_and_space(jpeg)
        add(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w} {h}] "
            f"/Resources << /XObject << /Im0 {5 + 3 * i} 0 R >> >> "
            f"/Contents {4 + 3 * i} 0 R >>".encode()
        )
        content = f"q {w} 0 0 {h} 0 0 cm /Im0 Do Q".encode()
        add(f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream")
        head = (
            f"<< /Type /XObject /Subtype /Image /Width {w} /Height {h} /ColorSpace /{space} "
            f"/BitsPerComponent 8 /Filter /DCTDecode /Length {len(jpeg)} >>\nstream\n"
        ).encode()
        add(head + jpeg + b"\nendstream")
    xref = len(out)
    out.extend(f"xref\n0 {len(offsets) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.extend(f"{off:010d} 00000 n \n".encode())
    out.extend(
        f"trailer\n<< /Size {len(offsets) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(out)


def extract_jpegs(pdf: bytes) -> list[bytes]:
    """The embedded page JPEGs, untouched.

    Our own layout is parsed directly; any other PDF falls back to PyMuPDF's image extraction
    (still the original JPEG stream for DCT images).
    """
    found = []
    for match in _STREAM.finditer(pdf):
        start = match.end()
        found.append(pdf[start : start + int(match.group(1))])
    if found and all(j[:2] == b"\xff\xd8" for j in found):
        return found
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        out = []
        for page in doc:
            images = page.get_images(full=True)
            if not images:
                raise ValueError("a page has no embedded image")
            info = doc.extract_image(images[0][0])
            if info.get("ext") != "jpeg":
                raise ValueError("a page image is not a JPEG")
            out.append(bytes(info["image"]))
        return out
    finally:
        doc.close()


def check_limits(jpegs: Sequence[bytes], pdf: bytes | None = None) -> list[str]:
    """Where a generated scan would break Lemely's scan limits: a generator bug, not a test case."""
    problems: list[str] = []
    if len(jpegs) > MAX_SCAN_PAGES:
        problems.append(f"{len(jpegs)} pages exceeds {MAX_SCAN_PAGES}")
    total = 0
    for i, jpeg in enumerate(jpegs):
        w, h, _ = _size_and_space(jpeg)
        total += w * h
        if w * h > MAX_PAGE_PX:
            problems.append(f"page {i + 1}: {w * h} px exceeds {MAX_PAGE_PX}")
        if w * h > MAX_DECODE_PX:
            problems.append(f"page {i + 1}: decode {w * h} px exceeds {MAX_DECODE_PX}")
    if pdf is not None and len(pdf) > MAX_SCAN_BYTES:
        problems.append(f"{len(pdf)} bytes exceeds {MAX_SCAN_BYTES}")
    return problems
