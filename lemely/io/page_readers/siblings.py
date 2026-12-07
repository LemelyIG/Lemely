"""Closed, hashed sibling sets: the blank papers the readers compare a photograph with.

A sibling set holds, for each paper (keyed by the code it prints, e.g. ``0625/22/M/J/25``),
every page's masked layout, printed page number and the paper's printed code, all taken from
the blank question-paper PDF. Where those things sit is read from the PDF's text layer, so
nothing here assumes a board's layout.

The set is *closed* when it holds every sibling the caller expects and at least two papers.
A set that is not closed can never prove a paper by layout (v17 §1.3, §3.1): the readers
abstain, because a missing sibling is a sibling the layout could not be told apart from.
``manifest_hash`` pins the exact content and goes into the evidence version.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
import pymupdf
from PIL import Image

from lemely.io.page_readers.frame import (
    COARSE,
    COARSE_H,
    COARSE_W,
    PAGE_H,
    PAGE_W,
    coarsen,
    ink_map,
)
from lemely.io.page_readers.matching import Template
from lemely.io.pdf_canonical import open_checked_pdf

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping

    from lemely.io.page_readers.frame import Gray, Ink

SET_VERSION = "b9-siblings-1"
_CODE = re.compile(r"^\d{4}/\d{2}/[A-Z]/[A-Z]/\d{2}$")
_FOOTER_TOP = 0.955  # layout below this fraction of the page height is the footer: masked
_BAND = 0.06  # a printed page number sits within this fraction of the top or bottom edge
_CODE_BAND = 0.88  # the printed code sits below this fraction of the page height
_PAD = 8  # pixels of margin kept around a printed number or code
_MAX_PAGES = 80


class SiblingSetError(ValueError):
    """A blank paper that cannot make a trustworthy reference."""


@dataclass(frozen=True, slots=True, eq=False)
class ReferencePage:
    """One page of a blank paper.

    ``layout`` is the coarse ink map with the footer, page numbers and codes of the whole
    set masked, so layout never repeats what N and P read. ``number`` is the printed page
    number's ink in the full-size frame; the cover has none.
    """

    paper: str
    ordinal: int
    cover: bool
    layout: Ink
    number: Template | None


@dataclass(frozen=True, slots=True, eq=False)
class SiblingSet:
    """The papers, their pages and printed codes, and the content hash."""

    pages_by_paper: Mapping[str, tuple[ReferencePage, ...]]
    code_templates: Mapping[str, Template]
    expected: frozenset[str]
    manifest_hash: str

    @property
    def papers(self) -> tuple[str, ...]:
        return tuple(sorted(self.pages_by_paper))

    def pages(self, paper: str) -> tuple[ReferencePage, ...]:
        return self.pages_by_paper[paper]

    @property
    def closed(self) -> bool:
        """Every expected sibling is present and there is at least one to tell it from."""
        return len(self.pages_by_paper) >= 2 and self.expected == set(self.pages_by_paper)

    @classmethod
    def from_pdfs(
        cls, pdfs: Mapping[str, bytes], *, expected: Collection[str] | None = None
    ) -> SiblingSet:
        """Build a set from blank question-paper PDFs keyed by the code each one prints."""
        if not pdfs:
            raise SiblingSetError("a sibling set needs at least one paper")
        parsed = {paper: _parse(paper, data) for paper, data in sorted(pdfs.items())}
        mask = _footer_mask(parsed)
        pages: dict[str, tuple[ReferencePage, ...]] = {}
        codes: dict[str, Template] = {}
        for paper, items in parsed.items():
            ref_pages = []
            for p in items:
                number = None
                if p.number is not None:
                    top, left, bottom, right = p.number
                    number = Template(str(p.ordinal), top, left, p.ink[top:bottom, left:right])
                ref_pages.append(
                    ReferencePage(
                        paper=paper,
                        ordinal=p.ordinal,
                        cover=p.ordinal == 1 and p.number is None,
                        layout=coarsen(p.ink) & ~mask,
                        number=number,
                    )
                )
            pages[paper] = tuple(ref_pages)
            code = next((p for p in items if p.code is not None), None)
            if code is None or code.code is None:
                raise SiblingSetError(f"{paper}: no page prints a paper code")
            top, left, bottom, right = code.code
            codes[paper] = Template(paper, top, left, code.ink[top:bottom, left:right])
        wanted = frozenset(expected) if expected is not None else frozenset(pages)
        return cls(
            pages_by_paper=pages,
            code_templates=codes,
            expected=wanted,
            manifest_hash=_hash(pages, codes, wanted),
        )


@dataclass(frozen=True, slots=True, eq=False)
class _Page:
    ordinal: int
    ink: Ink
    number: tuple[int, int, int, int] | None
    code: tuple[int, int, int, int] | None


def _pad(
    x0: float, y0: float, x1: float, y1: float, sx: float, sy: float
) -> tuple[int, int, int, int]:
    top = max(0, int(y0 * sy) - _PAD)
    left = max(0, int(x0 * sx) - _PAD)
    bottom = min(PAGE_H, int(y1 * sy) + _PAD + 1)
    right = min(PAGE_W, int(x1 * sx) + _PAD + 1)
    return top, left, bottom, right


def _render(page: pymupdf.Page) -> Gray:
    rect = page.rect
    matrix = pymupdf.Matrix(PAGE_W / rect.width, PAGE_H / rect.height)  # type: ignore[no-untyped-call]
    pix = page.get_pixmap(matrix=matrix, colorspace=pymupdf.csGRAY, alpha=False)
    gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
    if gray.shape != (PAGE_H, PAGE_W):
        resized = Image.fromarray(gray).resize((PAGE_W, PAGE_H), Image.Resampling.BILINEAR)
        gray = np.asarray(resized, dtype=np.uint8)
    return gray


def _words(page: pymupdf.Page) -> list[tuple[float, float, float, float, str]]:
    raw = page.get_text("words")  # type: ignore[no-untyped-call]
    if not isinstance(raw, list):
        return []
    return [(float(w[0]), float(w[1]), float(w[2]), float(w[3]), str(w[4])) for w in raw]


def _parse(paper: str, data: bytes) -> list[_Page]:
    try:
        doc = open_checked_pdf(data)
    except Exception as exc:
        raise SiblingSetError(f"{paper}: not a readable PDF") from exc
    try:
        if not 1 <= doc.page_count <= _MAX_PAGES:
            raise SiblingSetError(f"{paper}: {doc.page_count} pages is out of range")
        out: list[_Page] = []
        for index in range(doc.page_count):
            ordinal = index + 1
            page = doc.load_page(index)  # type: ignore[no-untyped-call]
            height = float(page.rect.height)
            sx, sy = PAGE_W / float(page.rect.width), PAGE_H / height
            words = _words(page)
            code_box: tuple[int, int, int, int] | None = None
            for x0, y0, x1, y1, text in words:
                if y0 >= _CODE_BAND * height and _CODE.match(text):
                    if text != paper:
                        raise SiblingSetError(f"{paper}: page {ordinal} prints {text}")
                    code_box = _pad(x0, y0, x1, y1, sx, sy)
                    break
            number_box: tuple[int, int, int, int] | None = None
            edge = [
                (x0, y0, x1, y1)
                for x0, y0, x1, y1, text in words
                if text == str(ordinal) and (y1 >= (1 - _BAND) * height or y0 <= _BAND * height)
            ]
            if edge:
                far = max(edge, key=lambda r: abs((r[1] + r[3]) / 2 - height / 2))
                number_box = _pad(*far, sx, sy)
            out.append(_Page(ordinal, ink_map(_render(page)), number_box, code_box))
        return out
    finally:
        doc.close()  # type: ignore[no-untyped-call]


def _footer_mask(parsed: Mapping[str, list[_Page]]) -> Ink:
    """Cells of the coarse frame that hold any footer, number or code across the whole set."""
    mask = np.zeros((COARSE_H, COARSE_W), dtype=np.bool_)
    mask[int(_FOOTER_TOP * COARSE_H) :, :] = True
    for items in parsed.values():
        for p in items:
            for box in (p.number, p.code):
                if box is not None:
                    top, left, bottom, right = box
                    mask[
                        top // COARSE : -(-bottom // COARSE), left // COARSE : -(-right // COARSE)
                    ] = True
    return mask


def _hash(
    pages: Mapping[str, tuple[ReferencePage, ...]],
    codes: Mapping[str, Template],
    expected: frozenset[str],
) -> str:
    digest = hashlib.sha256(SET_VERSION.encode())

    def feed(label: str, array: Ink | None = None, *ints: int) -> None:
        digest.update(f"|{label}:{','.join(map(str, ints))}:".encode())
        if array is not None:
            digest.update(str(array.shape).encode())
            digest.update(np.packbits(array).tobytes())

    for code in sorted(expected):
        feed("expected:" + code)
    for paper in sorted(pages):
        feed("paper:" + paper)
        for page in pages[paper]:
            feed("page", page.layout, page.ordinal, int(page.cover))
            if page.number is not None:
                feed("number", page.number.ink, page.number.top, page.number.left)
        feed("code", codes[paper].ink, codes[paper].top, codes[paper].left)
    return digest.hexdigest()
