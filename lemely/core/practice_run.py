"""Pure helpers for the practice run (redesign lane L3). No I/O, no session.

The run checks one question at a time. These functions turn stored check
outcomes into the numbers the screen shows: the combo, where to resume,
which topic the set is about, which scheme points were met, and topic mastery.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence


@dataclass(frozen=True, slots=True)
class CheckPoint:
    """One mark-scheme point and the marker's verdict on it."""

    text: str
    verdict: str
    note: str | None


def combo_stats(outcomes: Sequence[tuple[int, int]]) -> tuple[int, int]:
    """Return ``(current, best)`` runs of full-mark answers, in check order.

    A question worth 0 marks never counts as full, so it breaks a run.
    """
    current = best = 0
    for awarded, maximum in outcomes:
        if maximum > 0 and awarded >= maximum:
            current += 1
            best = max(best, current)
        else:
            current = 0
    return current, best


def resume_index(checked: Sequence[bool]) -> int:
    """Where a returning student picks up.

    The first unchecked question after the last checked one. If there is none,
    the first unchecked question anywhere. If every question is checked, the last one.
    """
    if not checked:
        return 0
    last = max((i for i, done in enumerate(checked) if done), default=-1)
    for i in range(last + 1, len(checked)):
        if not checked[i]:
            return i
    for i, done in enumerate(checked):
        if not done:
            return i
    return len(checked) - 1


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


def check_points(
    mark_scheme_points: Sequence[str], corrected: Mapping[str, object] | None
) -> tuple[CheckPoint, ...]:
    """Join the marker's per-point verdicts onto the scheme text, by position.

    Point ids are ``p1..pn`` in scheme order (``quiz_question_to_scheme_question``).
    The first verdict for an id wins (``dedupe_point_verdicts``' rule). Without
    verdicts, ``matched_point_ids`` decides. If the marker reported neither, it
    said nothing per point, and an empty tuple is returned rather than a
    fabricated list of misses.
    """
    if not corrected or not mark_scheme_points:
        return ()
    raw_verdicts = corrected.get("point_verdicts") or []
    by_id: dict[str, Mapping[str, object]] = {}
    if isinstance(raw_verdicts, list):
        for verdict in raw_verdicts:
            if isinstance(verdict, dict):
                point_id = str(verdict.get("point_id"))
                by_id.setdefault(point_id, verdict)
    raw_matched = corrected.get("matched_point_ids") or []
    matched = {str(p) for p in raw_matched} if isinstance(raw_matched, list) else set()
    if not by_id and not matched:
        return ()
    points: list[CheckPoint] = []
    for i, text in enumerate(mark_scheme_points):
        point_id = f"p{i + 1}"
        found = by_id.get(point_id)
        if found is not None:
            note = str(found.get("note") or "").strip() or None
            points.append(CheckPoint(text=text, verdict=str(found.get("verdict")), note=note))
        else:
            verdict = "awarded" if point_id in matched else "withheld"
            points.append(CheckPoint(text=text, verdict=verdict, note=None))
    return tuple(points)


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
    "CheckPoint",
    "check_points",
    "combo_stats",
    "covered_topics",
    "focus_topic",
    "mastery_ratio",
    "resume_index",
]
