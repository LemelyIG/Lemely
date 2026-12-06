"""Pure helpers for the practice run (redesign lane L3). No I/O, no session.

The run is submitted and marked once, at the end. These functions give the
screen where to resume, which topic the set is about, and topic mastery.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence


def resume_index(answered: Sequence[bool]) -> int:
    """Where a returning student picks up: the first question with no saved answer.

    If every question has an answer, the last one.
    """
    for i, done in enumerate(answered):
        if not done:
            return i
    return max(len(answered) - 1, 0)


def focus_topic(
    included_topics: Sequence[str], question_topics: Sequence[str | None]
) -> str | None:
    """The one topic a set is about, or ``None`` for a mixed set."""
    if len(included_topics) == 1:
        return included_topics[0]
    distinct = {t for t in question_topics if t}
    if len(distinct) == 1:
        return next(iter(distinct))
    return None


def covered_topics(question_topics: Sequence[str | None]) -> tuple[str, ...]:
    """Distinct non-empty question topics, in first-seen order."""
    seen: dict[str, None] = {}
    for topic in question_topics:
        if topic:
            seen.setdefault(topic, None)
    return tuple(seen)


def mastery_ratio(rows: Iterable[tuple[int, int]]) -> float | None:
    """Marks earned over marks available, or ``None`` when nothing was available."""
    earned = available = 0
    for awarded, maximum in rows:
        earned += awarded
        available += maximum
    if available <= 0:
        return None
    return earned / available


__all__ = [
    "covered_topics",
    "focus_topic",
    "mastery_ratio",
    "resume_index",
]
