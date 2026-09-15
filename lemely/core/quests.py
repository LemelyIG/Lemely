"""Daily quests (D1c) — pure rule definitions and progress derivation.

Three quests every day, one per kind, each counting real ``xp_events`` by
source on one civil date. Progress is **derived from ``xp_events`` on every
read, never incremented** — this module has no notion of "increment" at
all, only "count and compare to target". The repo layer
(:class:`~lemely.db.quest_repo.QuestService`) is the only place that resolves
real ``xp_events`` counts and persists anything (a ``quest_progress`` row's
completion + reward event id, mirroring ``lemely.core.achievements``'s split
between pure rule and stateful repo).

No quest definition's ``source`` is ever ``"quest_completed"`` — a quest's
own XP reward can never count towards completing it (D1c behaviour 1).
"""

from __future__ import annotations

from dataclasses import dataclass

#: XP awarded once, the first time a quest's derived progress reaches its
#: target (D1c behaviour 2). The one constant — ``QuestService`` awards
#: exactly this amount via ``XpService.award``, and a `Quest` row's
#: `xp_reward` column is stamped from this same constant at creation time,
#: so the number a student sees on a quest and the XP they actually receive
#: can never drift apart.
QUEST_XP = 20


@dataclass(frozen=True, slots=True)
class QuestDefinition:
    """One of the three quests a day always offers."""

    kind: str
    title: str
    target: int
    source: str
    """The ``xpsource`` value this quest's progress counts on the quest's
    civil date. Never ``"quest_completed"`` — see this module's docstring."""


#: Exactly three, one per :class:`~lemely.db.models.enums.QuestKind`. Copy is
#: literal, per D1c behaviour 3 — "Mark one paper", "Review 10 flashcards",
#: "Finish one practice set" — no streaks-of-quests, no multipliers, no
#: "friends completed this" language.
QUEST_DEFINITIONS: tuple[QuestDefinition, ...] = (
    QuestDefinition(kind="mark_paper", title="Mark one paper", target=1, source="paper_corrected"),
    QuestDefinition(
        kind="review_cards",
        title="Review 10 flashcards",
        target=10,
        source="flashcard_reviewed",
    ),
    QuestDefinition(
        kind="complete_practice",
        title="Finish one practice set",
        target=1,
        source="quiz_completed",
    ),
)


@dataclass(frozen=True, slots=True)
class QuestProgressState:
    """One quest's derived progress against real activity counts."""

    kind: str
    title: str
    target: int
    progress: int
    """``min(count, target)`` — never exceeds ``target``."""


def derive_progress(counts_by_source: dict[str, int]) -> list[QuestProgressState]:
    """Today's three quest states from per-source ``xp_events`` counts.

    ``counts_by_source`` must already be scoped to one student and one civil
    date — this function has no opinion about who or when, only about the
    counts it is handed. A source absent from the dict counts as zero, so a
    caller need only include the sources that actually had events that day.
    """
    return [
        QuestProgressState(
            kind=definition.kind,
            title=definition.title,
            target=definition.target,
            progress=min(counts_by_source.get(definition.source, 0), definition.target),
        )
        for definition in QUEST_DEFINITIONS
    ]


def is_complete(state: QuestProgressState) -> bool:
    """Whether ``state``'s progress has reached its target."""
    return state.progress >= state.target


__all__ = [
    "QUEST_DEFINITIONS",
    "QUEST_XP",
    "QuestDefinition",
    "QuestProgressState",
    "derive_progress",
    "is_complete",
]
