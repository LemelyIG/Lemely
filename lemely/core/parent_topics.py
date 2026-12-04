"""Parent topic ranking for the redesigned parent screens (lane L11).

:func:`rank_topics` turns a child's history into the "Topics costing marks"
list. For every subject it takes the topics that lost marks on that subject's
last three papers, ranks them by marks lost, and adds a Better/Worse/Same
trend and the child's own practice on the topic over the past seven days. Pure: no I/O, and
``now`` is injected.

**Basis.** Past papers only (:func:`~lemely.core.history.is_paper`). A
subject with no past paper falls back to its last three records of any
origin, so a quiz-only subject still has a list (the P-04 screen this
replaces surfaced quiz-only topics too).

**Trend.** The topic's accuracy on the latest record in the basis pool that
carries it, against the one before, with
:func:`~lemely.core.analytics.compare_performance`'s ±0.02 dead band. One
record reads as "same".

**Practice.** Quiz-origin records of the same subject from the last seven
days with question evidence for the topic. Legacy records with no question
evidence use their stored weaknesses. Marks sum across those attempts.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

from lemely.core.history import PaperRecord, is_paper

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from lemely.core.schemas import WeakArea

RECENT_PAPERS = 3
PRACTICE_WINDOW = timedelta(days=7)
TREND_DEAD_BAND = 0.02

Trend = Literal["better", "worse", "same"]


@dataclass(frozen=True, slots=True)
class TopicPaperLoss:
    """Marks a topic lost on one basis paper."""

    paper_id: str
    recorded_at: str
    lost_marks: int


@dataclass(frozen=True, slots=True)
class PracticeTally:
    """Practice on a topic in the past seven days."""

    count: int = 0
    awarded_marks: int = 0
    maximum_marks: int = 0


@dataclass(frozen=True, slots=True)
class RankedTopic:
    """One ranked row: a topic in a subject and what it is costing."""

    subject_code: str
    topic: str
    lost_marks: int
    basis_papers: int
    trend: Trend
    papers: tuple[TopicPaperLoss, ...]
    practice: PracticeTally


def paper_id(record: PaperRecord) -> str:
    """Human paper identity, ``"0580/42"`` (subject/paper+variant)."""
    m = record.metadata
    return f"{m.subject_code}/{m.paper_number}{m.paper_variant}"


def _parse(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _area(record: PaperRecord, topic: str) -> WeakArea | None:
    return next((a for a in record.weak_areas if a.topic == topic), None)


def _trend(pool: list[PaperRecord], topic: str) -> Trend:
    accuracies = [area.accuracy for r in pool if (area := _area(r, topic)) is not None]
    if len(accuracies) < 2:
        return "same"
    delta = accuracies[-1] - accuracies[-2]
    if delta > TREND_DEAD_BAND:
        return "better"
    if delta < -TREND_DEAD_BAND:
        return "worse"
    return "same"


def _practice(
    records: list[PaperRecord],
    topic: str,
    now: datetime,
    evidence: Mapping[str, Mapping[str, PracticeTally]] | None,
) -> PracticeTally:
    count = awarded = maximum = 0
    for record in records:
        if is_paper(record):
            continue
        when = _parse(record.recorded_at)
        if when is None or not (now - PRACTICE_WINDOW <= when <= now):
            continue
        if evidence is not None and record.attempt_id is not None and record.attempt_id in evidence:
            if tally := evidence[record.attempt_id].get(topic):
                count += 1
                awarded += tally.awarded_marks
                maximum += tally.maximum_marks
            continue
        area = _area(record, topic)
        if area is None:
            continue
        count += 1
        awarded += area.maximum_marks - area.lost_marks
        maximum += area.maximum_marks
    return PracticeTally(count=count, awarded_marks=awarded, maximum_marks=maximum)


def rank_topics(
    records: Sequence[PaperRecord],
    *,
    now: datetime,
    practice_evidence: Mapping[str, Mapping[str, PracticeTally]] | None = None,
) -> list[RankedTopic]:
    """Rank every subject's costly topics, most marks lost first.

    ``records`` is a child's history in recorded order (oldest first), as
    :class:`~lemely.core.history.StudentHistory` stores it.
    """
    by_subject: dict[str, list[PaperRecord]] = {}
    for record in records:
        by_subject.setdefault(record.metadata.subject_code, []).append(record)

    ranked: list[RankedTopic] = []
    for subject, subject_records in by_subject.items():
        papers = [r for r in subject_records if is_paper(r)]
        pool = papers or subject_records
        basis = pool[-RECENT_PAPERS:]
        losses: dict[str, list[TopicPaperLoss]] = {}
        for record in reversed(basis):
            for area in record.weak_areas:
                if area.lost_marks > 0:
                    losses.setdefault(area.topic, []).append(
                        TopicPaperLoss(paper_id(record), record.recorded_at, area.lost_marks)
                    )
        for topic, paper_losses in losses.items():
            ranked.append(
                RankedTopic(
                    subject_code=subject,
                    topic=topic,
                    lost_marks=sum(p.lost_marks for p in paper_losses),
                    basis_papers=len(basis),
                    trend=_trend(pool, topic),
                    papers=tuple(paper_losses),
                    practice=_practice(subject_records, topic, now, practice_evidence),
                )
            )
    ranked.sort(key=lambda t: (-t.lost_marks, t.subject_code, t.topic))
    return ranked


__all__ = [
    "PRACTICE_WINDOW",
    "RECENT_PAPERS",
    "TREND_DEAD_BAND",
    "PracticeTally",
    "RankedTopic",
    "TopicPaperLoss",
    "Trend",
    "paper_id",
    "rank_topics",
]
