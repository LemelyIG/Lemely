"""Closed, hashed sibling sets: the blank papers the readers compare a photograph with.

A sibling set holds, for each paper (keyed by the code it prints, e.g. ``0625/22/M/J/25``),
every page's masked layout, printed page number and the paper's printed code, all taken from
the blank question-paper PDF. Where those things sit is read from the PDF's text layer, so
nothing here assumes a board's layout.

The set is *closed* when it holds every sibling the caller expects and at least two papers.
A set that is not closed can never prove a paper by layout (v17 §1.3, §3.1): the readers
abstain, because a missing sibling is a sibling the layout could not be told apart from.
``manifest_hash`` pins the exact content and goes into the evidence version.

Which siblings a paper has is not always three. March (F/M) sessions print variant 2 only, so a
caller that knows what Cambridge published for the session passes ``published`` (see
``sibling_codes``) and the set is expected to hold exactly those. A paper that is the only one
printed for its session is a *lone* set: it is closed with one paper, but a lone set has no
sibling to tell a page from, so layout cannot prove the paper (``layout_decides`` is false), and
P has no other code to differ from, so it abstains too. A March paper therefore gets only cover and
answer-sheet evidence: neither names a paper, and the readers that follow a named paper (position,
printed number) have none to read.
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
    FOOT_SCALE,
    PAGE_H,
    PAGE_W,
    coarsen,
    ink_map,
)
from lemely.io.page_readers.matching import Template, thin
from lemely.io.pdf_canonical import open_checked_pdf

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from pathlib import Path

    from lemely.io.page_readers.frame import Gray, Ink

SET_VERSION = "b9-siblings-1"
_CODE = re.compile(r"^\d{4}/\d{2}/[A-Z]/[A-Z]/\d{2}$")
_FOOTER_TOP = 0.955  # layout below this fraction of the page height is the footer: masked
_BAND = 0.06  # a printed page number sits within this fraction of the top or bottom edge
_CODE_BAND = 0.88  # the printed code sits below this fraction of the page height
_TEMPLATE_PAD = 4  # pixels (at footer scale) kept around a printed number or code: its own ink
_MASK_PAD = 8  # pixels (in the 1x frame) of margin masked from layout around one
_MAX_PAGES = 80
_MAX_PDF_BYTES = 40_000_000  # a blank question paper is a few hundred kB; refuse anything absurd
_PAPER = re.compile(r"^(\d{4})/([1-9])([1-3])/(F/M|M/J|O/N)/(\d{2})$")
_SESSION_LETTER = {"F/M": "m", "M/J": "s", "O/N": "w"}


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
    lone: bool = False  # the one paper Cambridge printed for the session, not a partial set

    @property
    def papers(self) -> tuple[str, ...]:
        return tuple(sorted(self.pages_by_paper))

    def pages(self, paper: str) -> tuple[ReferencePage, ...]:
        return self.pages_by_paper[paper]

    @property
    def closed(self) -> bool:
        """Every expected sibling is present, with a paper to tell it from or as a lone set."""
        if self.expected != set(self.pages_by_paper):
            return False
        return len(self.pages_by_paper) >= 2 or (self.lone and len(self.pages_by_paper) == 1)

    @property
    def layout_decides(self) -> bool:
        """Whether layout can tell papers apart: it needs at least two to choose between."""
        return len(self.pages_by_paper) >= 2

    @classmethod
    def from_pdfs(
        cls,
        pdfs: Mapping[str, bytes],
        *,
        expected: Collection[str] | None = None,
        lone: bool = False,
    ) -> SiblingSet:
        """Build a set from blank question-paper PDFs keyed by the code each one prints.

        ``lone`` says the single expected paper is the only one printed for its session. It
        needs ``expected`` to name exactly one paper, so a partial set cannot pass as lone.
        """
        if not pdfs:
            raise SiblingSetError("a sibling set needs at least one paper")
        parsed = {paper: _parse(paper, data) for paper, data in sorted(pdfs.items())}
        mask = _footer_mask(parsed)
        pages: dict[str, tuple[ReferencePage, ...]] = {}
        codes: dict[str, Template] = {}
        for paper, items in parsed.items():
            ref_pages = [
                ReferencePage(
                    paper=paper,
                    ordinal=p.ordinal,
                    cover=p.ordinal == 1 and p.number is None,
                    layout=coarsen(p.ink) & ~mask,
                    number=p.number,
                )
                for p in items
            ]
            pages[paper] = tuple(ref_pages)
            code = next((p.code for p in items if p.code is not None), None)
            if code is None:
                raise SiblingSetError(f"{paper}: no page prints a paper code")
            codes[paper] = code
        wanted = frozenset(expected) if expected is not None else frozenset(pages)
        if lone and (expected is None or len(wanted) != 1):
            raise SiblingSetError("a lone set must expect exactly one named paper")
        return cls(
            pages_by_paper=pages,
            code_templates=codes,
            expected=wanted,
            manifest_hash=_hash(pages, codes, wanted, lone=lone),
            lone=lone,
        )


@dataclass(frozen=True, slots=True, eq=False)
class _Page:
    ordinal: int
    ink: Ink  # the 1x frame's ink map, for layout
    number: Template | None  # footer-scale ink of the printed page number
    code: Template | None  # footer-scale ink of the printed paper code


def _box(
    x0: float, y0: float, x1: float, y1: float, sx: float, sy: float
) -> tuple[int, int, int, int]:
    """A word's box in the footer-scale frame, padded; ``(top, left, bottom, right)``."""
    pad = _TEMPLATE_PAD
    top = max(0, int(y0 * sy) - pad)
    left = max(0, int(x0 * sx) - pad)
    bottom = min(PAGE_H * FOOT_SCALE, int(y1 * sy) + pad + 1)
    right = min(PAGE_W * FOOT_SCALE, int(x1 * sx) + pad + 1)
    return top, left, bottom, right


def _render(page: pymupdf.Page, scale: int) -> Gray:
    rect = page.rect
    w, h = PAGE_W * scale, PAGE_H * scale
    matrix = pymupdf.Matrix(w / rect.width, h / rect.height)  # type: ignore[no-untyped-call]
    pix = page.get_pixmap(matrix=matrix, colorspace=pymupdf.csGRAY, alpha=False)
    gray = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
    if gray.shape != (h, w):
        resized = Image.fromarray(gray).resize((w, h), Image.Resampling.BILINEAR)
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
            sx = PAGE_W * FOOT_SCALE / float(page.rect.width)
            sy = PAGE_H * FOOT_SCALE / height
            words = _words(page)
            foot = ink_map(_render(page, FOOT_SCALE))
            code: Template | None = None
            for x0, y0, x1, y1, text in words:
                if y0 >= _CODE_BAND * height and _CODE.match(text):
                    if text != paper:
                        raise SiblingSetError(f"{paper}: page {ordinal} prints {text}")
                    top, left, bottom, right = _box(x0, y0, x1, y1, sx, sy)
                    code = Template(paper, top, left, thin(foot[top:bottom, left:right]))
                    break
            number: Template | None = None
            edge = [
                (x0, y0, x1, y1)
                for x0, y0, x1, y1, text in words
                if text == str(ordinal) and (y1 >= (1 - _BAND) * height or y0 <= _BAND * height)
            ]
            if edge:
                far = max(edge, key=lambda r: abs((r[1] + r[3]) / 2 - height / 2))
                top, left, bottom, right = _box(*far, sx, sy)
                number = Template(str(ordinal), top, left, thin(foot[top:bottom, left:right]))
            out.append(_Page(ordinal, ink_map(_render(page, 1)), number, code))
        return out
    finally:
        doc.close()  # type: ignore[no-untyped-call]


def _footer_mask(parsed: Mapping[str, list[_Page]]) -> Ink:
    """Cells of the coarse frame that hold any footer, number or code across the whole set."""
    mask = np.zeros((COARSE_H, COARSE_W), dtype=np.bool_)
    mask[int(_FOOTER_TOP * COARSE_H) :, :] = True
    for items in parsed.values():
        for p in items:
            for t in (p.number, p.code):
                if t is not None:
                    top = t.top // FOOT_SCALE - _MASK_PAD
                    left = t.left // FOOT_SCALE - _MASK_PAD
                    bottom = top + -(-t.ink.shape[0] // FOOT_SCALE) + 2 * _MASK_PAD
                    right = left + -(-t.ink.shape[1] // FOOT_SCALE) + 2 * _MASK_PAD
                    mask[
                        max(top, 0) // COARSE : -(-bottom // COARSE),
                        max(left, 0) // COARSE : -(-right // COARSE),
                    ] = True
    return mask


def _hash(
    pages: Mapping[str, tuple[ReferencePage, ...]],
    codes: Mapping[str, Template],
    expected: frozenset[str],
    *,
    lone: bool = False,
) -> str:
    digest = hashlib.sha256(SET_VERSION.encode())
    if lone:  # only a lone set feeds the marker, so every other set keeps its hash
        digest.update(b"|lone:")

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


# What Cambridge printed is passed as a mapping from ``"0625/2/F/M/23"`` (subject, paper number
# without its variant, series, year; see ``published_key``) to the variants printed, e.g. ``{2}``.
_VARIANTS: tuple[int, ...] = (1, 2, 3)


def published_key(code: str) -> str | None:
    """The catalogue key of a paper code (its variant left out), or ``None`` if malformed."""
    match = _PAPER.match(code)
    if match is None:
        return None
    subject, paper, _, session, year = match.groups()
    return f"{subject}/{paper}/{session}/{year}"


def sibling_codes(
    code: str, published: Mapping[str, Collection[int]] | None = None
) -> tuple[str, ...]:
    """The paper's variants of the same paper number and session, itself included.

    Sorted. Variants 1 to 3 unless ``published`` lists what Cambridge printed for this paper
    and session (March prints variant 2 only): then exactly those. A session the catalogue does
    not list, a listing that is empty or holds a variant outside 1 to 3, and a listing that
    leaves out the paper itself all fall back to 1 to 3, so an unknown never closes a set.
    A code that is not of the printed ``0625/22/M/J/25`` shape has none.
    """
    match = _PAPER.match(code)
    if match is None:
        return ()
    subject, paper, own, session, year = match.groups()
    variants = _VARIANTS
    listed = published.get(f"{subject}/{paper}/{session}/{year}") if published is not None else None
    if listed is not None:
        chosen = sorted({int(v) for v in listed if isinstance(v, int) and not isinstance(v, bool)})
        if chosen and set(chosen) <= set(_VARIANTS) and int(own) in chosen:
            variants = tuple(chosen)
    return tuple(f"{subject}/{paper}{variant}/{session}/{year}" for variant in variants)


def blank_pdf_name(code: str) -> str | None:
    """The corpus file name of a paper's blank question paper, e.g. ``0625_s25_qp_22.pdf``."""
    match = _PAPER.match(code)
    if match is None:
        return None
    subject, paper, variant, session, year = match.groups()
    return f"{subject}_{_SESSION_LETTER[session]}{year}_qp_{paper}{variant}.pdf"


def load_sibling_set(
    code: str, folder: Path, *, published: Mapping[str, Collection[int]] | None = None
) -> SiblingSet:
    """Build the sibling set of ``code`` from the blank papers in ``folder``.

    ``published`` is what Cambridge printed (see ``sibling_codes``). When it says the paper is
    the only one printed for its session, the set is lone and closes on that one paper.

    A sibling whose file is missing leaves the set open, so the layout reader abstains for it
    (v17 §1.3). Names come only from a code that matched the printed shape, so no input can
    reach outside ``folder``. Raises ``SiblingSetError`` for a code without siblings, for a
    folder holding none of them, and for a file that is oversize or not a usable paper.
    """
    codes = sibling_codes(code, published)
    if not codes:
        raise SiblingSetError("not a paper code with sibling variants")
    pdfs: dict[str, bytes] = {}
    for sibling in codes:
        name = blank_pdf_name(sibling)
        path = folder / name if name is not None else None
        if path is None or not path.is_file():
            continue
        if path.stat().st_size > _MAX_PDF_BYTES:
            raise SiblingSetError(f"{name}: larger than a blank question paper can be")
        pdfs[sibling] = path.read_bytes()
    lone = len(codes) == 1  # only a catalogued one-variant session can be this short
    return SiblingSet.from_pdfs(pdfs, expected=codes, lone=lone)  # raises for a folder holding none
