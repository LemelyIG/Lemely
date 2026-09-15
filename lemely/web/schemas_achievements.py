"""Achievements API DTOs (D1) — ``GET /api/student/achievements``.

Every ``AchievementDTO`` on the wire is backed by a persisted
``mastery_events`` row (:class:`~lemely.db.achievement_repo.MasteryEventRow`)
— there is no ``POST`` here or anywhere else, because an achievement
describes XP-earning behaviour a student's history already shows rather
than something a client can claim.

``title``/``detail`` are the plain-language, factual copy this codebase
promises (D1's own "no superlatives" rule) — composed once, in
:mod:`lemely.web.routers.achievements`, from the row's ``kind``/``evidence``,
never invented client-side.
"""

from __future__ import annotations

from pydantic import Field

from lemely.web.schemas import ApiModel


class AchievementDTO(ApiModel):
    """One earned achievement, plain-language and factual.

    ``subjectCode``/``subjectName`` are ``None`` for ``weekly_top3`` and
    ``comeback`` — only ``subject_mastery`` carries a subject.
    ``evidence`` is the row's raw evidence dict, passed straight through for
    a caller that wants the underlying numbers/dates behind ``detail``
    rather than the sentence itself.
    """

    id: str
    kind: str
    subjectCode: str | None = None
    subjectName: str | None = None
    title: str
    detail: str
    earnedAt: str
    evidence: dict[str, str | int | list[str] | None] = Field(default_factory=dict)


class AchievementListDTO(ApiModel):
    """Response for ``GET /api/student/achievements``."""

    achievements: list[AchievementDTO] = Field(default_factory=list)


__all__ = ["AchievementDTO", "AchievementListDTO"]
