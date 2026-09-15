"""Daily quests API DTOs (D1c) — ``GET /api/student/quests``.

Every ``QuestDTO`` on the wire is backed by a persisted ``quests`` row
(:class:`~lemely.db.quest_repo.QuestView`) with progress derived fresh from
``xp_events`` — there is no ``POST`` here, mirroring
:mod:`lemely.web.schemas_achievements`: a quest's progress is a fact about
activity the student's own history already shows, never something a client
can claim or increment.
"""

from __future__ import annotations

from datetime import date  # noqa: TC003 - pydantic needs the real type at runtime

from pydantic import Field

from lemely.web.schemas import ApiModel


class QuestDTO(ApiModel):
    """One quest, with progress derived fresh on every read.

    ``progress`` never exceeds ``target``. ``completedAt`` is ``null`` until
    the quest's derived progress first reaches ``target``, and never
    changes after that — the exact moment the reward was attempted (D1c
    behaviour 1/2), not the moment the underlying XP event, if any, posted.
    """

    id: str
    kind: str
    title: str
    target: int
    progress: int
    xpReward: int
    completedAt: str | None = None


class QuestDayDTO(ApiModel):
    """One civil date's quest set — always exactly three quests once generated."""

    date: date
    quests: list[QuestDTO] = Field(default_factory=list)


class QuestListDTO(ApiModel):
    """Response for ``GET /api/student/quests`` — today's three quests."""

    quests: list[QuestDTO] = Field(default_factory=list)


class QuestHistoryDTO(ApiModel):
    """Response for ``GET /api/student/quests?days=N`` — the last ``N`` civil dates."""

    days: list[QuestDayDTO] = Field(default_factory=list)


__all__ = ["QuestDTO", "QuestDayDTO", "QuestHistoryDTO", "QuestListDTO"]
