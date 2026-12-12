"""Exact-option checks for supplied MCQ leaves (v17 §3.3).

These rules compare evidence supplied by the caller. They do not acquire evidence or
verify its provenance. A trusted pipeline must bind the fields to the frozen paper,
image and region; this helper alone must not authorize a result.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Option = Literal["A", "B", "C", "D", "blank", "multiple", "unreadable"]
Ink = Literal["present", "absent", "unknown"]


@dataclass(frozen=True)
class OptionRegion:
    """Pinned option region with independent page and readability checks."""

    question_id: str
    page_id: str
    region_id: str
    readable: bool = False
    uncropped: bool = False
    identified: bool = False
    writable_verified: bool = False


@dataclass(frozen=True)
class OptionRead:
    """A reader's observation tied to the same pinned option region."""

    question_id: str
    page_id: str
    region_id: str
    option: Option
    read_id: str = ""
    readable: bool = False
    uncropped: bool = False


@dataclass(frozen=True)
class InkEvidence:
    """Local ink evidence tied to an option region; absent is not itself proof of a blank."""

    question_id: str
    page_id: str
    region_id: str
    ink: Ink
    independent_local: bool = False


@dataclass(frozen=True)
class OptionCheck:
    """A resolved option or blank, or an unresolved leaf to hold or flag."""

    resolved: bool
    option: Literal["A", "B", "C", "D", "blank"] | None = None


def check_exact_option(
    region: OptionRegion,
    first: OptionRead,
    second: OptionRead,
    ink: InkEvidence,
) -> OptionCheck:
    """Require exact agreement on a readable, identified, uncropped option region.

    A blank additionally needs a verified writable page and independent local evidence
    that response ink is absent. Multiple marks and unreadable observations are always
    unresolved. This is evidence checking, not a comparison with the scheme key.
    """
    unresolved = OptionCheck(resolved=False)
    key = (region.question_id, region.page_id, region.region_id)
    if not all(key) or not (region.identified and region.readable and region.uncropped):
        return unresolved
    for read in (first, second):
        if (read.question_id, read.page_id, read.region_id) != key:
            return unresolved
        if not (read.readable and read.uncropped):
            return unresolved
    if not first.read_id or not second.read_id or first.read_id == second.read_id:
        return unresolved
    if first.option != second.option:
        return unresolved
    if first.option in ("A", "B", "C", "D"):
        return OptionCheck(resolved=True, option=first.option)
    if first.option == "blank" and (
        region.writable_verified
        and ink.independent_local
        and ink.ink == "absent"
        and (ink.question_id, ink.page_id, ink.region_id) == key
    ):
        return OptionCheck(resolved=True, option="blank")
    return unresolved
