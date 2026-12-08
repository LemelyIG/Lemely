"""The pool of blank question papers the generator draws from, and who is whose sibling.

File names follow the corpus convention ``0625_s25_qp_22.pdf`` (subject, series letter, year,
``qp``, paper number and variant). A pool never assumes a sibling set is complete: it lists
what is on disk, and ``scripts.synthcap.catalogue`` records what Cambridge printed. The PDFs are
untrusted data; they are opened only with PyMuPDF and only when a page count or a render is
asked for.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pymupdf

if TYPE_CHECKING:
    from collections.abc import Iterable

NAME = re.compile(r"^(\d{4})_([msw])(\d{2})_qp_([1-9])([1-3])\.pdf$")
SERIES = {"m": "F/M", "s": "M/J", "w": "O/N"}
MAX_PDF_BYTES = 40_000_000


@dataclass(frozen=True)
class PoolPaper:
    code: str  # the code the paper prints, e.g. 0625/22/M/J/25
    subject: str
    paper: int
    variant: int
    series: str
    year: str
    path: Path

    @property
    def session_key(self) -> tuple[str, str, str]:
        return (self.subject, self.series, self.year)

    @property
    def component_key(self) -> str:
        """The catalogue key: subject, paper number, series and year (no variant)."""
        return f"{self.subject}/{self.paper}/{self.series}/{self.year}"


def parse_name(name: str) -> PoolPaper | None:
    """The paper a corpus file name describes, or ``None`` if it is not a question paper."""
    match = NAME.match(name)
    if match is None:
        return None
    subject, letter, year, paper, variant = match.groups()
    series = SERIES[letter]
    code = f"{subject}/{paper}{variant}/{series}/{year}"
    return PoolPaper(code, subject, int(paper), int(variant), series, year, Path(name))


class Pool:
    """Papers by printed code, with sibling and near-foreign lookups."""

    def __init__(self, papers: Iterable[PoolPaper]) -> None:
        self.papers: dict[str, PoolPaper] = {
            p.code: p for p in sorted(papers, key=lambda p: p.code)
        }
        self._pages: dict[str, int] = {}

    def __len__(self) -> int:
        """The number of papers in the pool."""
        return len(self.papers)

    def codes(self) -> list[str]:
        return list(self.papers)

    def sessions(self) -> list[tuple[str, str, str]]:
        return sorted({p.session_key for p in self.papers.values()})

    def of_session(self, subject: str, series: str, year: str) -> list[PoolPaper]:
        return [p for p in self.papers.values() if p.session_key == (subject, series, year)]

    def variants(self, code: str) -> list[PoolPaper]:
        """Other variants of the same component in the same session (the variant siblings)."""
        me = self.papers[code]
        return [
            p
            for p in self.papers.values()
            if p.component_key == me.component_key and p.code != code
        ]

    def near_foreign(self, code: str) -> list[PoolPaper]:
        """Papers not in the sibling set whose code differs by a year, a series or a component."""
        me = self.papers[code]
        out = []
        for p in self.papers.values():
            if p.subject != me.subject or p.component_key == me.component_key:
                continue
            same = (p.paper == me.paper, p.series == me.series, p.year == me.year)
            if sum(same) == 2:  # exactly one thing differs: year, series or component
                out.append(p)
        return out

    def page_count(self, code: str) -> int:
        if code not in self._pages:
            path = self.papers[code].path
            if path.stat().st_size > MAX_PDF_BYTES:
                raise ValueError(f"{path.name}: larger than a blank question paper can be")
            doc = pymupdf.open(str(path))
            try:
                self._pages[code] = doc.page_count
            finally:
                doc.close()
        return self._pages[code]

    def read(self, code: str) -> bytes:
        path = self.papers[code].path
        if path.stat().st_size > MAX_PDF_BYTES:
            raise ValueError(f"{path.name}: larger than a blank question paper can be")
        return path.read_bytes()


def scan_pool(roots: Iterable[Path]) -> Pool:
    """Every ``*_qp_*.pdf`` file under ``roots`` (files only); the first root wins a duplicate."""
    found: dict[str, PoolPaper] = {}
    for root in roots:
        for path in sorted(Path(root).rglob("*_qp_*.pdf")):
            if not path.is_file():
                continue
            paper = parse_name(path.name)
            if paper is None or paper.code in found:
                continue
            found[paper.code] = PoolPaper(
                paper.code,
                paper.subject,
                paper.paper,
                paper.variant,
                paper.series,
                paper.year,
                path,
            )
    return Pool(found.values())
