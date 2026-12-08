"""The server-side "pages are missing" rule (v17 §0, owner decision C).

Pages are missing when there are **fewer photos than the paper's printed non-blank pages** (the
cover counts). If the paper or the photo count is unknown, nothing is flagged: an unflagged record
takes the ordinary marking path, which is the fail-closed outcome for a paid action.

The rule reads two numbers the server computed itself. A "flagged" value sent by a client is never
an input. It writes nothing and blocks nothing: ordinary marking is the same whatever it says.

Pure: it takes any object with ``total_pages`` and ``blank_pages`` (the shipped
``lemely.io.question_paper_pages.QuestionPaperPages`` is one), so ``core`` never imports ``io``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class PrintedPages(Protocol):
    """What the page table knows of a paper: its printed pages, blank ones included."""

    @property
    def total_pages(self) -> int:
        """Every printed page, ``BLANK PAGE`` ones included."""
        ...

    @property
    def blank_pages(self) -> int:
        """How many of them are printed ``BLANK PAGE``."""
        ...


@dataclass(frozen=True, slots=True)
class PageCheck:
    """The outcome: ``flagged`` is true only when the count is known to fall short.

    ``have`` and ``expected_min`` are ``None`` when unknown, for display only.
    """

    flagged: bool
    have: int | None
    expected_min: int | None


def _count(value: object) -> int | None:
    """A real photo count (an int above zero, not a bool), else unknown.

    A count of zero is a failed count, not a paper with no pages: it must never offer a paid run.
    """
    if type(value) is int and value > 0:
        return value
    return None


def _expected_min(expected: PrintedPages | None) -> int | None:
    """The non-blank printed pages, or unknown for no paper or page facts that cannot be right."""
    if expected is None:
        return None
    total, blank = expected.total_pages, expected.blank_pages
    if type(total) is not int or type(blank) is not int:
        return None
    if total <= 0 or blank < 0 or blank >= total:
        return None
    return total - blank


def page_check(have: int | None, expected: PrintedPages | None) -> PageCheck:
    """Whether fewer photos than printed non-blank pages were supplied.

    ``have`` is the number of photos or PDF pages the record holds, counted by the server.
    ``expected`` is the page table's entry for the paper the person **confirmed** (never the
    detected one).
    """
    counted = _count(have)
    minimum = _expected_min(expected)
    flagged = counted is not None and minimum is not None and counted < minimum
    return PageCheck(flagged=flagged, have=counted, expected_min=minimum)
