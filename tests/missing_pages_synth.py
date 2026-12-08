"""Synthetic papers, photographs and answer sheets for the local page readers (B9).

Everything here is invented: blank "papers" drawn as real PDFs with a text layer,
"photographs" made by perspective-warping a rendered page onto a desk with blur, noise,
shading and handwriting-like ink, and answer sheets drawn as a lattice of ovals. They
exercise the readers' mechanics and the planted controls only. They are not evidence of
accuracy on real student photographs, which need the captures the owner provides.
"""

from __future__ import annotations

import io
from typing import TYPE_CHECKING, Literal

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFilter

if TYPE_CHECKING:
    from collections.abc import Sequence

A4_W, A4_H = 595.0, 842.0
_WORDS = [
    "force",
    "mass",
    "speed",
    "energy",
    "wave",
    "light",
    "heat",
    "circuit",
    "current",
    "voltage",
    "pressure",
    "density",
    "lens",
    "mirror",
    "metal",
    "liquid",
    "gas",
    "cell",
    "power",
    "field",
    "charge",
    "atom",
    "nucleus",
    "beam",
    "motor",
    "spring",
    "graph",
    "table",
    "value",
    "unit",
    "measure",
    "total",
    "rate",
    "time",
    "distance",
]

Kind = Literal["mcq", "theory"]


def _rng(*parts: int) -> np.random.Generator:
    return np.random.default_rng([abs(p) for p in parts])


def _line(page: pymupdf.Page, rng: np.random.Generator, x: float, y: float, width: float) -> None:
    text = ""
    while len(text) < width / 4.6:
        text += _WORDS[int(rng.integers(len(_WORDS)))] + " "
    page.insert_text((x, y), text[: int(width / 4.6)].strip(), fontsize=9, fontname="helv")


def _question_page(page: pymupdf.Page, kind: Kind, variant: int, ordinal: int) -> None:
    rng = _rng(variant, ordinal, 7)
    y = 70.0
    q = (ordinal - 2) * 4 + 1
    while y < 760:
        page.insert_text((46, y), str(q), fontsize=10, fontname="helv")
        lines = int(rng.integers(2, 5))
        for i in range(lines):
            _line(page, rng, 70, y + 12 * i, float(rng.integers(260, 440)))
        y += 12 * lines + 6
        if rng.random() < 0.55:
            fw, fh = float(rng.integers(90, 200)), float(rng.integers(40, 120))
            fx = float(rng.integers(300, 380))
            page.draw_rect(pymupdf.Rect(fx, y - 8, fx + fw, y - 8 + fh), width=0.8)
            y += fh
        if kind == "mcq":
            for letter in "ABCD":
                page.insert_text((70, y + 10), letter, fontsize=9, fontname="helv")
                _line(page, rng, 92, y + 10, float(rng.integers(80, 300)))
                y += 17
        else:
            for _ in range(int(rng.integers(2, 6))):
                page.draw_line((70, y + 6), (520, y + 6), width=0.4)
                y += 17
        y += 14
        q += 1


def _cover_page(page: pymupdf.Page) -> None:
    """Sibling covers look alike: the layout does not depend on the variant."""
    rng = _rng(0, 99)
    page.insert_text((60, 90), "Cambridge IGCSE", fontsize=22, fontname="helv")
    page.insert_text((60, 125), "PHYSICS", fontsize=16, fontname="helv")
    page.draw_rect(pymupdf.Rect(60, 170, 535, 230), width=1.0)
    page.draw_line((70, 195), (520, 195), width=0.5)
    page.insert_text((70, 190), "Candidate name", fontsize=9, fontname="helv")
    for i in range(int(rng.integers(5, 9))):
        _line(page, rng, 60, 300 + 14 * i, 420)


def _footer(page: pymupdf.Page, code: str, ordinal: int) -> None:
    page.insert_text((50, 822), "UCLES 2025", fontsize=7, fontname="helv")
    page.insert_text((235, 822), code, fontsize=8, fontname="helv")
    page.insert_text((500, 822), "[Turn over", fontsize=8, fontname="helv")
    if ordinal > 1:
        x = 48.0 if ordinal % 2 == 0 else 538.0
        page.insert_text((x, 836), str(ordinal), fontsize=9, fontname="helv")


def make_pdf(code: str, *, variant: int, pages: int = 6, kind: Kind = "mcq") -> bytes:
    """A blank paper: a cover then question pages, code and page number in the footer.

    ``variant`` decides the layout, so two variants are siblings with different layouts;
    the same ``variant`` under two codes is a sibling that differs only in its printed code.
    """
    doc = pymupdf.open()
    for ordinal in range(1, pages + 1):
        page = doc.new_page(width=A4_W, height=A4_H)
        if ordinal == 1:
            _cover_page(page)
        else:
            _question_page(page, kind, variant, ordinal)
        _footer(page, code, ordinal)
    data = doc.tobytes()
    doc.close()
    return data


def render(pdf: bytes, *, width: int = 1000, height: int = 1414) -> list[np.ndarray]:
    """Every page of a PDF as a ``height`` x ``width`` grayscale array."""
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    out: list[np.ndarray] = []
    for page in doc:
        matrix = pymupdf.Matrix(width / A4_W, height / A4_H)
        pix = page.get_pixmap(matrix=matrix, colorspace=pymupdf.csGRAY)
        out.append(np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width).copy())
    doc.close()
    return out


def make_answer_sheet(*, filled: bool, seed: int = 0, rows: int = 40) -> np.ndarray:
    """A Cambridge-style multiple-choice answer sheet: numbered rows of A B C D ovals."""
    rng = _rng(seed, 5)
    img = Image.new("L", (1000, 1414), 255)
    draw = ImageDraw.Draw(img)
    draw.text((330, 60), "ANSWER SHEET", fill=0)
    draw.rectangle((80, 100, 920, 150), outline=0, width=2)
    per_col = rows // 2
    for col in range(2):
        x0 = 130 + col * 450
        for r in range(per_col):
            y = 230 + r * 52
            draw.text((x0 - 50, y + 4), str(col * per_col + r + 1), fill=0)
            pick = int(rng.integers(4))
            for k in range(4):
                cx = x0 + k * 70
                box = (cx - 17, y - 11, cx + 17, y + 11)
                if filled and k == pick:
                    draw.ellipse(box, fill=40, outline=0, width=2)
                else:
                    draw.ellipse(box, outline=0, width=2)
    return np.asarray(img, dtype=np.uint8)


def photograph(
    page: np.ndarray,
    *,
    seed: int,
    angle: float = 0.0,
    tilt: float = 0.0,
    blur: float = 1.0,
    noise: float = 6.0,
    shade: float = 25.0,
    ink: Literal["none", "hand", "circles"] = "none",
    crop_bottom: float = 0.0,
    blank_footer: bool = False,
    desk: bool = True,
    scale: float = 0.7,
    shift: tuple[int, int] = (0, 0),
    out_size: tuple[int, int] = (1200, 1600),
) -> bytes:
    """A phone-style JPEG of a rendered page.

    ``angle`` rotates the page in degrees, ``tilt`` pulls the top edge in as a fraction of
    the width (a perspective), ``crop_bottom`` cuts that fraction off the page's bottom
    (a page the frame or a crop cut short), ``blank_footer`` whites out the footer band
    (glare, a finger), ``desk=False`` gives a page that fills the frame (a scan), and
    ``scale`` is how much of the frame a desk page spans and ``shift`` moves it (pixels), so
    the frame can cut its edges.
    """
    rng = _rng(seed, 11)
    src = Image.fromarray(page)
    if ink != "none":
        src = _add_ink(src, ink, rng)
    if blank_footer:
        src = src.copy()
        ImageDraw.Draw(src).rectangle((0, int(src.height * 0.955), src.width, src.height), fill=240)
    if crop_bottom:
        keep = int(src.height * (1 - crop_bottom))
        src = src.crop((0, 0, src.width, keep))
    ow, oh = out_size
    if desk:
        canvas = Image.new("L", (ow, oh), 70)
        fit = min(ow * scale / src.width, oh * scale / src.height)
        sw, sh = int(src.width * fit), int(src.height * fit)
        small = src.resize((sw, sh), Image.Resampling.BILINEAR)
        pad = Image.new("L", (sw + 2, sh + 2), 235)
        pad.paste(small, (1, 1))
        if tilt:
            w, h = sw + 2, sh + 2
            squeezed = ((tilt * w, 0.0), (w - tilt * w, 0.0), (float(w), float(h)), (0.0, float(h)))
            corners = ((0.0, 0.0), (float(w), 0.0), (float(w), float(h)), (0.0, float(h)))
            pad = pad.transform(
                (w, h),
                Image.Transform.PERSPECTIVE,
                _perspective(squeezed, corners),
                Image.Resampling.BILINEAR,
                fillcolor=70,
            )
        rot = pad.rotate(angle, expand=True, resample=Image.Resampling.BILINEAR, fillcolor=70)
        mask = Image.new("L", pad.size, 255).rotate(angle, expand=True)
        canvas.paste(
            rot, ((ow - rot.width) // 2 + shift[0], (oh - rot.height) // 2 + shift[1]), mask
        )
        img = canvas
    else:
        img = src.resize((ow, oh), Image.Resampling.BILINEAR).rotate(
            angle, resample=Image.Resampling.BILINEAR, fillcolor=235
        )
    arr = np.asarray(img, dtype=np.float32)
    yy, xx = np.mgrid[0:oh, 0:ow]
    arr = arr - shade * (xx / ow) * 0.8 - shade * (yy / oh) * 0.2
    arr = arr + rng.normal(0, noise, arr.shape)
    img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    if blur:
        img = img.filter(ImageFilter.GaussianBlur(blur))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82)
    return buf.getvalue()


def _perspective(
    dst: Sequence[tuple[float, float]], src: Sequence[tuple[float, float]]
) -> tuple[float, ...]:
    """PIL coefficients that send each output point ``dst[i]`` to the source point ``src[i]``."""
    a: list[list[float]] = []
    b: list[float] = []
    for (x, y), (u, v) in zip(dst, src, strict=True):
        a.append([x, y, 1.0, 0.0, 0.0, 0.0, -u * x, -u * y])
        b.append(u)
        a.append([0.0, 0.0, 0.0, x, y, 1.0, -v * x, -v * y])
        b.append(v)
    return tuple(float(c) for c in np.linalg.lstsq(np.array(a), np.array(b), rcond=None)[0])


def _add_ink(img: Image.Image, kind: str, rng: np.random.Generator) -> Image.Image:
    img = img.convert("L").copy()
    draw = ImageDraw.Draw(img)
    w, h = img.size
    if kind == "hand":
        for _ in range(14):
            x, y = float(rng.integers(120, w - 200)), float(rng.integers(120, h - 160))
            pts = [(x, y)]
            for _ in range(int(rng.integers(8, 20))):
                x += float(rng.normal(14, 9))
                y += float(rng.normal(0, 8))
                pts.append((x, y))
            draw.line(pts, fill=60, width=3)
    else:
        for _ in range(10):
            cx, cy = float(rng.integers(120, w - 120)), float(rng.integers(140, h - 160))
            draw.ellipse((cx - 18, cy - 12, cx + 18, cy + 12), outline=50, width=3)
    return img


def stack(images: Sequence[bytes]) -> list[tuple[str, bytes]]:
    """Name a record's images ``p1``, ``p2``, ... in order."""
    return [(f"p{i + 1}", data) for i, data in enumerate(images)]
