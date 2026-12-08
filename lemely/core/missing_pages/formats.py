"""The confirmed paper and the frozen format table (v17 §6.2, owner decision F).

A claim names the paper the person confirmed (board, syllabus, component, variant, session, year).
The server looks the format up in this closed table. A paper outside the table has **no** format
(``None``), which needs both feature switches on. There is no default and no fallback: a wrong
"multiple choice" or "written" here would send a paper down the wrong binder.

This table is its own, on purpose. ``lemely.io.det.profiles`` has a paper-number map too, but it is
mutable (``register_profile``), defaults unknown syllabi to multiple choice for paper 1 and lets
cover text win. It must never be imported here.

Editing the table is deliberate: bump :data:`FORMAT_TABLE_VERSION`, update
:data:`FORMAT_TABLE_SHA256`, and update the pinned copy in ``tests/test_missing_pages_formats.py``.

Pure: no disk, no network, no database.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal

if TYPE_CHECKING:
    from collections.abc import Mapping

Format = Literal["theory", "mcq"]
SessionCode = Literal["m", "s", "w"]

#: The CAIE session code (as in ``0625_s24``) to the name the page table and the app use.
SESSION_LABELS: Final = MappingProxyType({"m": "Feb/Mar", "s": "May/June", "w": "Oct/Nov"})

_BOARD = re.compile(r"[a-z]{2,12}")
_SYLLABUS = re.compile(r"[0-9a-z]{3,8}")
# ASCII digits, no sign, no leading zero: one spelling per paper. ``\d`` would take any script.
_KEY = re.compile(
    r"(?P<board>[a-z]{2,12}):(?P<syllabus>[0-9a-z]{3,8}):(?P<component>[1-9]):"
    r"(?P<variant>[1-9]):(?P<session>[msw]):(?P<year>[1-9][0-9]{3})"
)

COMPONENTS: Final = range(1, 10)
VARIANTS: Final = range(1, 10)
YEARS: Final = range(2000, 2100)


class InvalidConfirmedPaper(ValueError):
    """A confirmed paper that is not in the one canonical spelling."""


@dataclass(frozen=True, slots=True)
class ConfirmedPaper:
    """The paper a person confirmed. Every field is checked, so no other spelling exists.

    ``session`` is the CAIE code: ``m`` (Feb/Mar), ``s`` (May/June) or ``w`` (Oct/Nov).
    """

    board: str
    syllabus: str
    component: int
    variant: int
    session: str
    year: int

    def __post_init__(self) -> None:
        """Reject anything but the one spelling: wrong type, shape, range or code."""
        if not (isinstance(self.board, str) and _BOARD.fullmatch(self.board)):
            raise InvalidConfirmedPaper("board")
        if not (isinstance(self.syllabus, str) and _SYLLABUS.fullmatch(self.syllabus)):
            raise InvalidConfirmedPaper("syllabus")
        for name, value, allowed in (
            ("component", self.component, COMPONENTS),
            ("variant", self.variant, VARIANTS),
            ("year", self.year, YEARS),
        ):
            # ``bool`` is an ``int``, and a float is not a number of a paper: both are refused.
            if type(value) is not int or value not in allowed:
                raise InvalidConfirmedPaper(name)
        if not (isinstance(self.session, str) and self.session in SESSION_LABELS):
            raise InvalidConfirmedPaper("session")

    @property
    def session_label(self) -> str:
        """``Feb/Mar``, ``May/June`` or ``Oct/Nov``: what the page table is keyed on."""
        return SESSION_LABELS[self.session]

    def canonical(self) -> str:
        """The one text a claim pins, e.g. ``caie:0625:2:2:s:2025``. It never holds a newline."""
        return (
            f"{self.board}:{self.syllabus}:{self.component}:{self.variant}:"
            f"{self.session}:{self.year}"
        )

    @classmethod
    def parse(cls, text: str) -> ConfirmedPaper:
        """The paper a canonical text names. Anything but the exact spelling is refused."""
        match = _KEY.fullmatch(text) if isinstance(text, str) else None
        if match is None:
            raise InvalidConfirmedPaper("confirmed_paper")
        return cls(
            board=match["board"],
            syllabus=match["syllabus"],
            component=int(match["component"]),
            variant=int(match["variant"]),
            session=match["session"],
            year=int(match["year"]),
        )


#: Version of the table below. Bump it with every edit.
FORMAT_TABLE_VERSION: Final = 1

#: ``(board, syllabus, component)`` to format. Closed: a key that is not here has no format.
#: Physics (0625) papers 1 and 2 are multiple choice; every other launch paper is written;
#: Physics practical paper 5 is not offered, so it is left out.
FORMAT_TABLE: Final[Mapping[tuple[str, str, int], Format]] = MappingProxyType(
    {
        ("caie", "0625", 1): "mcq",
        ("caie", "0625", 2): "mcq",
        ("caie", "0625", 3): "theory",
        ("caie", "0625", 4): "theory",
        ("caie", "0625", 6): "theory",
        ("caie", "0580", 1): "theory",
        ("caie", "0580", 2): "theory",
        ("caie", "0580", 3): "theory",
        ("caie", "0580", 4): "theory",
        ("caie", "0606", 1): "theory",
        ("caie", "0606", 2): "theory",
        ("caie", "9709", 1): "theory",
        ("caie", "9709", 2): "theory",
        ("caie", "9709", 3): "theory",
        ("caie", "9709", 4): "theory",
        ("caie", "9709", 5): "theory",
        ("caie", "9709", 6): "theory",
    }
)


def table_digest() -> str:
    """SHA-256 of the table: its sorted ``[board, syllabus, component, format]`` rows as JSON."""
    rows = [[b, s, c, f] for (b, s, c), f in sorted(FORMAT_TABLE.items())]
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


#: The pinned digest of :data:`FORMAT_TABLE` at :data:`FORMAT_TABLE_VERSION`.
FORMAT_TABLE_SHA256: Final = "8df6b1b4b1adad2c426b65140b448d3421a1daa735bef490fe51680e8b5c8707"

if table_digest() != FORMAT_TABLE_SHA256:  # pragma: no cover - a deliberate edit forgot its pin
    raise RuntimeError("FORMAT_TABLE changed without a version bump and a new FORMAT_TABLE_SHA256")


def format_for(paper: ConfirmedPaper) -> Format | None:
    """The format of a confirmed paper, or ``None`` when the paper is not in the table."""
    return FORMAT_TABLE.get((paper.board, paper.syllabus, paper.component))
