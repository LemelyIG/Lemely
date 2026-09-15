"""Achievements (D1): ``GET /api/student/achievements`` — lazy evaluate, then list.

Student-only, structurally: no caller-supplied user id exists on this
route, so one student cannot read another's achievements. There is
deliberately no ``POST`` anywhere in this module — every achievement
describes XP-earning behaviour a student's own history, leaderboard
standing, or return-after-a-break already shows
(:mod:`lemely.core.achievements`); nothing here or in
:class:`~lemely.db.achievement_repo.AchievementService` ever writes an XP
event or lets a client assert one was earned.

**Copy composition lives here, not in the service or the DTO.** The service
persists ``kind``/``subject_code``/``period_key``/``evidence`` — the facts;
this router turns those facts into the factual, no-superlatives ``title``/
``detail`` sentences D1's Behaviours name literally (e.g. "Physics: three
A-grade papers in a row", "Top three on the class board, week of 8 Sep",
"Back after 16 days"), the same split every other DTO-composing router in
this codebase already makes (see ``lemely.web.routers.parent``'s
``_subject_name``/status-line helpers).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from lemely.db.achievement_repo import (  # noqa: TC001 - FastAPI resolves this at runtime
    AchievementService,
    MasteryEventRow,
)
from lemely.db.models.enums import MasteryKind, Role
from lemely.io.det.profiles import get_profile
from lemely.web.deps import AuthContext, get_achievement_service, require_role
from lemely.web.schemas_achievements import AchievementDTO, AchievementListDTO

router = APIRouter(
    prefix="/api/student/achievements", dependencies=[Depends(require_role(Role.student))]
)

_MONTH_ABBREVIATIONS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)


def _subject_name(code: str) -> str:
    """Translated subject name, falling back to the raw code (mirrors ``routers.parent``)."""
    return get_profile(code).name or code


def _day_month(iso_date: str) -> str:
    """``"2026-09-08"`` -> ``"8 Sep"`` — the exact "week of <day> <month>" format D1 asks for."""
    _year, month, day = (int(part) for part in iso_date.split("-"))
    return f"{day} {_MONTH_ABBREVIATIONS[month - 1]}"


def _title_and_detail(row: MasteryEventRow) -> tuple[str, str]:
    """Compose the factual copy for one row from its ``kind``/``evidence``."""
    if row.kind is MasteryKind.subject_mastery:
        # `row.subject_code` is `None` when the FK's `ON DELETE SET NULL`
        # already fired (the subject was removed after the badge was
        # earned) — `evidence["subject_code"]` still carries the original
        # code from evaluation time, so fall back to it before giving up on
        # a subject name entirely.
        code = row.subject_code or row.evidence.get("subject_code")
        subject_name = _subject_name(str(code)) if code else None
        grades = row.evidence.get("grades")
        title = (
            f"{subject_name}: three A-grade papers in a row"
            if subject_name
            else "Three A-grade papers in a row"
        )
        detail = f"Papers graded {', '.join(grades)}" if isinstance(grades, list) else ""
        return title, detail

    if row.kind is MasteryKind.weekly_top3:
        scope = row.evidence.get("scope")
        rank = row.evidence.get("rank")
        week_start = row.evidence.get("week_start")
        scope_label = "class" if scope == "class" else "global"
        title = f"Top three on the {scope_label} board, week of {_day_month(str(week_start))}"
        detail = f"Ranked #{rank} that week" if rank is not None else ""
        return title, detail

    # comeback
    gap_days = row.evidence.get("gap_days")
    returned_on = row.evidence.get("returned_on")
    title = f"Back after {gap_days} days"
    detail = f"Returned on {returned_on}" if returned_on else ""
    return title, detail


def achievement_to_dto(row: MasteryEventRow) -> AchievementDTO:
    """Project one persisted row to the wire DTO — shared with ``routers.parent``.

    Public rather than private: :func:`~lemely.web.routers.parent
    .parent_child_overview` builds ``ChildOverviewDTO.recentAchievements``
    from the same :class:`~lemely.db.achievement_repo.MasteryEventRow` rows
    and must render the exact same title/detail copy a student sees on
    their own achievements screen — a second, independently written
    composer here would be exactly the kind of drift this module's
    docstring warns about.
    """
    title, detail = _title_and_detail(row)
    return AchievementDTO(
        id=str(row.id),
        kind=row.kind.value,
        subjectCode=row.subject_code,
        subjectName=_subject_name(row.subject_code) if row.subject_code else None,
        title=title,
        detail=detail,
        earnedAt=row.earned_at.isoformat(),
        evidence=row.evidence,
    )


@router.get("", response_model=AchievementListDTO)
def get_student_achievements(
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    service: Annotated[AchievementService, Depends(get_achievement_service)],
) -> AchievementListDTO:
    """Evaluate the three D1 triggers, then return the caller's full, current list.

    Lazy evaluation on every read (:meth:`AchievementService.evaluate`'s own
    docstring): a student who has earned nothing gets an empty list, never a
    404 — the same "an empty state is a fact, not a failure" contract every
    other student surface in this codebase follows.
    """
    rows = service.evaluate(auth.user_id)
    return AchievementListDTO(achievements=[achievement_to_dto(row) for row in rows])


__all__ = ["achievement_to_dto", "router"]
