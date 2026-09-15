"""Daily quests (D1c): ``GET /api/student/quests`` — today's three, or ``?days=N``'s history.

Student-only, structurally: no caller-supplied user id exists on this route,
so one student cannot read another's quests. There is deliberately no
``POST`` anywhere in this module, mirroring
:mod:`lemely.web.routers.achievements` — a quest's progress is a fact about
activity :class:`~lemely.db.quest_repo.QuestService` already derives from
``xp_events``, never something a client can claim.

Without ``?days=``, the response is exactly today's three quests (D1c's own
shape, and what the Overview quests card reads). With it, the response is the
last ``days`` civil dates (Profile's history panel) — the same
:class:`~lemely.db.quest_repo.QuestService` call, generalised, since today is
always the first day of a 1-day history.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from lemely.db.models.enums import Role
from lemely.db.quest_repo import (  # noqa: TC001 - FastAPI resolves this at runtime
    QuestDayView,
    QuestService,
    QuestView,
)
from lemely.web.deps import AuthContext, get_quest_service, require_role
from lemely.web.schemas_quests import QuestDayDTO, QuestDTO, QuestHistoryDTO, QuestListDTO

router = APIRouter(prefix="/api/student/quests", dependencies=[Depends(require_role(Role.student))])

#: Upper bound on ``?days=`` — Profile's history panel only ever asks for a
#: week (D1c's own interface); a larger window would let one request derive
#: progress for an unbounded number of past days.
_MAX_HISTORY_DAYS = 31


def _quest_to_dto(quest: QuestView) -> QuestDTO:
    return QuestDTO(
        id=str(quest.id),
        kind=quest.kind.value,
        title=quest.title,
        target=quest.target,
        progress=quest.progress,
        xpReward=quest.xp_reward,
        completedAt=quest.completed_at.isoformat() if quest.completed_at is not None else None,
    )


def _day_to_dto(day: QuestDayView) -> QuestDayDTO:
    return QuestDayDTO(date=day.quest_date, quests=[_quest_to_dto(q) for q in day.quests])


@router.get("", response_model=QuestListDTO | QuestHistoryDTO)
def get_student_quests(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[QuestService, Depends(get_quest_service)],
    days: Annotated[int | None, Query(ge=1, le=_MAX_HISTORY_DAYS)] = None,
) -> QuestListDTO | QuestHistoryDTO:
    """Today's three quests, generated on first read; ``?days=N`` for the last ``N`` days.

    Today's set always exists after this call (lazy generation), and only
    today can ever be completed or rewarded by this call. Every earlier day
    in a ``?days=`` window is read-only: if quests already exist for it,
    their progress is still freshly derived from ``xp_events`` for display,
    but reaching target on a past day never marks it complete or awards XP
    — only a live read of a day *while* it is still today can do that
    (``QuestService._ensure_and_derive``'s ``complete_if_reached`` gate). A
    day nobody read while it was "today" reports an empty ``quests`` list,
    never a backfilled one (D1c behaviour 4).
    """
    if days is None:
        return QuestListDTO(quests=[_quest_to_dto(q) for q in service.today(auth.user_id)])
    return QuestHistoryDTO(
        days=[_day_to_dto(day) for day in service.history(auth.user_id, days=days)]
    )


__all__ = ["router"]
