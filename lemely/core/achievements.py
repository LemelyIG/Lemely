"""The three honest achievement triggers (D1) — pure rule functions.

**Exactly three achievements exist, and this module is the one place that
detects any of them.** There is no fourth, no configurable rule set, and no
`POST` route anywhere in the codebase that awards an achievement directly —
every one of these describes something a student's real history already
shows (`lemely.db.achievement_repo.AchievementService` is the only caller,
and it only ever reads, never writes XP).

Every function here takes plain dataclasses and returns plain dataclasses —
no session, no ORM model, no clock beyond what the caller passes in. The
repo layer (`lemely.db.achievement_repo.AchievementService`) is the only
place that resolves real history/leaderboard/XP data into these inputs and
turns a :class:`MasteryCandidate` into a persisted `mastery_events` row.

Each rule computes its own `period_key` (the fact copied onto
`MasteryEvent.period_key`) so that re-running the same rule against the same
history always proposes the same candidates — the actual writing of a row is
made idempotent by the DB's unique index (migration `0037_mastery_events`),
not by this module remembering what it proposed last time.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import date

#: subject_mastery: the length a same-subject grade streak must reach.
MASTERY_STREAK_LENGTH = 3

#: subject_mastery: the only grades that count towards a streak.
MASTERY_GRADES = frozenset({"A*", "A"})

#: weekly_top3: the rank threshold ("top three").
WEEKLY_TOP3_RANK = 3

#: comeback: the minimum gap, in days, between two awarded-on dates.
COMEBACK_GAP_DAYS = 14


#: The value shapes an achievement's evidence dict actually holds — a grade
#: list, a date list, a single count/rank, a date string, or (`scope_id`)
#: `None`. Named once so the three rule functions, `MasteryCandidate`, and
#: `MasteryEventRow`/`AchievementDTO` downstream all agree on it rather than
#: each writing (or loosening to `object`) their own copy.
EvidenceValue = str | int | list[str] | None


@dataclass(frozen=True)
class MasteryCandidate:
    """One achievement a rule has detected — not yet written anywhere.

    `subject_code` is `None` for every kind except `subject_mastery`.
    `period_key` is the string `AchievementService` copies verbatim onto
    `MasteryEvent.period_key`; `evidence` is copied verbatim onto
    `MasteryEvent.evidence`.
    """

    kind: str
    subject_code: str | None
    period_key: str
    earned_on: date
    evidence: dict[str, EvidenceValue]


@dataclass(frozen=True)
class GradedPaper:
    """One grade-bearing paper, as much as the `subject_mastery` rule needs."""

    subject_code: str
    grade: str
    recorded_on: date


def subject_mastery_candidates(papers: list[GradedPaper]) -> list[MasteryCandidate]:
    """Every point in `papers` where a same-subject A*/A streak first reaches three.

    `papers` must already be filtered to grade-bearing papers (`is_paper` and
    a real grade — `lemely.core.history.is_grade_bearing`) and may span every
    subject; this function groups by `subject_code` itself, preserving each
    subject's own chronological order (the order `papers` arrives in).

    Within one subject, a run of three consecutive A*/A papers is a trigger
    **exactly once, at its third paper** — a fourth (or fifth, ...) A paper
    extending the same run is not a new trigger, because the run's counter
    keeps climbing past three without resetting to it. A grade outside
    `MASTERY_GRADES` breaks the run; a fresh run reaching three again after
    that is a new, later trigger with its own `period_key` ("a later dip
    then recovery earns it again with a new key" — the behaviour this
    function exists to give).
    """
    by_subject: dict[str, list[GradedPaper]] = {}
    for paper in papers:
        by_subject.setdefault(paper.subject_code, []).append(paper)

    candidates: list[MasteryCandidate] = []
    for subject_code, subject_papers in by_subject.items():
        streak: list[GradedPaper] = []
        for paper in subject_papers:
            if paper.grade in MASTERY_GRADES:
                streak.append(paper)
            else:
                streak = []
                continue
            if len(streak) == MASTERY_STREAK_LENGTH:
                window = streak[-MASTERY_STREAK_LENGTH:]
                candidates.append(
                    MasteryCandidate(
                        kind="subject_mastery",
                        subject_code=subject_code,
                        period_key=paper.recorded_on.isoformat(),
                        earned_on=paper.recorded_on,
                        evidence={
                            "subject_code": subject_code,
                            "paper_count": MASTERY_STREAK_LENGTH,
                            "grades": [p.grade for p in window],
                            "recorded_ats": [p.recorded_on.isoformat() for p in window],
                        },
                    )
                )
            # len(streak) > MASTERY_STREAK_LENGTH: still A*/A, but this is
            # not a new trigger — the run already fired at length 3.
    return candidates


@dataclass(frozen=True)
class WeeklyRank:
    """One board's result for the student in one previous, complete week."""

    scope: str
    """`"global"` or `"class"`."""

    scope_id: str | None
    """The class id for `scope="class"`; `None` for `"global"`."""

    rank: int | None
    """`None` when the student is unranked on this board that week."""

    week_start: date
    week_end: date


def weekly_top3_candidate(boards: list[WeeklyRank]) -> MasteryCandidate | None:
    """The first board in `boards` where the student ranked in the top three, if any.

    `boards` should already be scoped to one *previous, complete* week — this
    function never looks at "now" and has no opinion about which week is
    complete, only about ranks. Callers order `boards` by their own
    priority (`AchievementService` checks `global` first, then the
    student's enrolled classes) since the unique `(user_id, kind, NULL,
    period_key)` row means only one `weekly_top3` achievement can exist for
    a given week regardless of how many boards qualified.
    """
    for board in boards:
        if board.rank is not None and board.rank <= WEEKLY_TOP3_RANK:
            return MasteryCandidate(
                kind="weekly_top3",
                subject_code=None,
                period_key=board.week_start.isoformat(),
                earned_on=board.week_end,
                evidence={
                    "scope": board.scope,
                    "scope_id": board.scope_id,
                    "week_start": board.week_start.isoformat(),
                    "rank": board.rank,
                },
            )
    return None


def comeback_candidates(awarded_on_dates: list[date]) -> list[MasteryCandidate]:
    """Every gap of >= `COMEBACK_GAP_DAYS` days between consecutive XP-earning dates.

    `awarded_on_dates` is the student's full, unordered set of distinct
    `xp_events.awarded_on` dates. Each qualifying gap is its own candidate,
    keyed by the date that closed it (`returned_on`), so a student who has
    come back from more than one long absence earns the achievement once per
    absence, not just the most recent.
    """
    ordered = sorted(set(awarded_on_dates))
    candidates: list[MasteryCandidate] = []
    for previous, current in pairwise(ordered):
        gap_days = (current - previous).days
        if gap_days >= COMEBACK_GAP_DAYS:
            candidates.append(
                MasteryCandidate(
                    kind="comeback",
                    subject_code=None,
                    period_key=current.isoformat(),
                    earned_on=current,
                    evidence={
                        "gap_days": gap_days,
                        "returned_on": current.isoformat(),
                    },
                )
            )
    return candidates


__all__ = [
    "COMEBACK_GAP_DAYS",
    "MASTERY_GRADES",
    "MASTERY_STREAK_LENGTH",
    "WEEKLY_TOP3_RANK",
    "EvidenceValue",
    "GradedPaper",
    "MasteryCandidate",
    "WeeklyRank",
    "comeback_candidates",
    "subject_mastery_candidates",
    "weekly_top3_candidate",
]
