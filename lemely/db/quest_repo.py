"""``QuestService`` — lazy per-day quest generation and progress derivation (D1c).

Wires ``lemely.core.quests``'s pure definitions/derivation to real
``xp_events`` data and persists the one fact that must survive a re-read:
whether a quest has been completed, and which ``xp_events`` row (if any)
paid the reward. There is exactly one writer of ``quests``/``quest_progress``
— :meth:`QuestService.today` (and the ``days`` window
:meth:`QuestService.history` reads through the same path for today) — and it
is only ever called from ``GET /api/student/quests``
(:mod:`lemely.web.routers.quests`).

**Progress is derived from ``xp_events`` on every call, never incremented.**
``quest_progress`` stores only ``completed_at``/``reward_event_id`` — never a
running count — so a quest's progress can never drift from the activity that
actually earned it.

**Quest sets are generated lazily, and only for today** (D1c behaviour 4).
:meth:`history` never backfills a missing past day's set — a day nobody read
while it was "today" simply has no quest rows, and is reported with an empty
``quests`` list, exactly like :meth:`~lemely.db.achievement_repo
.AchievementService.list`'s "never evaluates" contract for a day range
instead of a single list.

**Idempotent creation lives at the database** (migration ``0038_quests``'s
``uq_quests_user_date_kind``), the same ``xp_repo.XpService.award``/
``AchievementService.evaluate`` pattern: a speculative insert per quest,
inside its own savepoint, and a violation of exactly that constraint means
"today's set already exists" and is swallowed.

**The reward goes through :func:`~lemely.db.xp_awards.award_xp_safely`**,
the single wrapper every other XP-awarding seam in this codebase already
uses (P5.2 chunk B; re-exported from :mod:`lemely.web.xp_awards` for the
four router call sites) — a genuine award failure (a DB hiccup) must never
turn an otherwise-successful read of the quests screen into an error,
exactly the reasoning that helper's own docstring gives for the four
original seams. ``completed_at`` is stamped the moment progress first
reaches target regardless of whether the underlying award actually
succeeded — completion is a fact about the student's real activity, not
about whether the reward happened to post — but ``reward_event_id`` is only
ever set when it did, so a caller can tell the two apart. Either way, this
is the *only* attempt: once ``completed_at`` is set, a later read never
calls :func:`~lemely.db.xp_awards.award_xp_safely` again for that quest.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from lemely.core.quests import QUEST_DEFINITIONS, QUEST_XP, derive_progress, is_complete
from lemely.db.models.engagement import Quest, QuestProgress, XpEvent
from lemely.db.models.enums import QuestKind, XpSource
from lemely.db.xp_awards import award_xp_safely
from lemely.db.xp_repo import DEFAULT_ZONE, civil_date_in_zone

if TYPE_CHECKING:
    from collections.abc import Callable
    from zoneinfo import ZoneInfo

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.xp_repo import UserZoneReader, XpService

#: The unique constraint migration ``0038_quests`` creates. Only an
#: ``IntegrityError`` naming exactly this constraint is treated as the
#: idempotent "today's set already exists" no-op — see this module's
#: docstring.
_DEDUPE_CONSTRAINT_NAME = "uq_quests_user_date_kind"

#: ``QuestKind`` keyed by :data:`~lemely.core.quests.QUEST_DEFINITIONS`'
#: ``kind`` string, resolved once at import time rather than re-parsed on
#: every quest created.
_KIND_BY_VALUE: dict[str, QuestKind] = {member.value: member for member in QuestKind}

log = structlog.get_logger(__name__)


def _utcnow() -> datetime:
    """Default clock: aware UTC now. Production wiring only — tests inject their own."""
    return datetime.now(UTC)


def _as_uuid(value: uuid.UUID | str) -> uuid.UUID:
    """Coerce a str/UUID to :class:`uuid.UUID`, raising ``ValueError`` if invalid."""
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"Identifier must be a UUID, got {value!r}") from exc


def _is_dedupe_violation(exc: IntegrityError) -> bool:
    """``True`` only for a violation of ``uq_quests_user_date_kind``.

    Any other ``IntegrityError`` (a foreign-key violation from an unknown
    ``user_id``, for instance) must keep propagating — see
    ``lemely.db.xp_repo._is_dedupe_violation``, the pattern this mirrors.
    """
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    return constraint_name == _DEDUPE_CONSTRAINT_NAME


@dataclass(frozen=True, slots=True)
class QuestView:
    """One quest, as read back with its progress derived fresh."""

    id: uuid.UUID
    kind: QuestKind
    title: str
    target: int
    progress: int
    xp_reward: int
    completed_at: datetime | None


@dataclass(frozen=True, slots=True)
class QuestDayView:
    """One civil date's quest set, for :meth:`QuestService.history`."""

    quest_date: date
    quests: list[QuestView]


class QuestService:
    """Generate, derive, and complete a student's daily quests."""

    def __init__(
        self,
        sessionmaker: sessionmaker[Session],
        xp_service: XpService,
        *,
        now: Callable[[], datetime] = _utcnow,
        zone: ZoneInfo = DEFAULT_ZONE,
        zones: UserZoneReader | None = None,
    ) -> None:
        """Wire the service to a session factory, the reward service, and a clock/zone.

        ``xp_service`` is the same process-wide :class:`~lemely.db.xp_repo.XpService`
        every other award seam uses (never a second instance) — see
        :func:`~lemely.web.deps.get_quest_service`. ``zones``/``zone`` mirror
        :class:`~lemely.db.xp_repo.XpService`'s own constructor exactly: a
        quest's civil date must agree with the student's own streak-day, or a
        quest generated "for today" could disagree with which day XP earned
        in the same request actually landed on.
        """
        self._sessionmaker = sessionmaker
        self._xp_service = xp_service
        self._now = now
        self._zone = zone
        self._zones = zones

    def _zone_for(self, user_id: uuid.UUID) -> ZoneInfo:
        """The zone this user's personal civil dates are computed in."""
        if self._zones is None:
            return self._zone
        return self._zones.zone_for(user_id)

    def today(self, user_id: uuid.UUID | str, *, now: datetime | None = None) -> list[QuestView]:
        """Today's three quests, creating them on first read, with fresh-derived progress.

        Idempotent and safe to call repeatedly the same day: a quest already
        completed on an earlier read is never re-awarded (see this module's
        docstring).
        """
        user_uuid = _as_uuid(user_id)
        moment = now if now is not None else self._now()
        quest_date = civil_date_in_zone(moment, zone=self._zone_for(user_uuid))
        return self._ensure_and_derive(
            user_uuid, quest_date, moment, create_if_missing=True, complete_if_reached=True
        )

    def history(
        self, user_id: uuid.UUID | str, *, days: int, now: datetime | None = None
    ) -> list[QuestDayView]:
        """The last ``days`` civil dates' quest sets, today first, most recent first.

        Only today's set is ever generated on demand; every earlier day in
        the window reports whatever set (if any) already exists for it — a
        day nobody read while it was "today" reports an empty ``quests``
        list, never a backfilled one (D1c behaviour 4).
        """
        user_uuid = _as_uuid(user_id)
        moment = now if now is not None else self._now()
        today_date = civil_date_in_zone(moment, zone=self._zone_for(user_uuid))
        views: list[QuestDayView] = []
        for offset in range(days):
            day = today_date - timedelta(days=offset)
            is_today = day == today_date
            quests = self._ensure_and_derive(
                user_uuid,
                day,
                moment,
                create_if_missing=is_today,
                complete_if_reached=is_today,
            )
            views.append(QuestDayView(quest_date=day, quests=quests))
        return views

    def _ensure_and_derive(
        self,
        user_uuid: uuid.UUID,
        quest_date: date,
        moment: datetime,
        *,
        create_if_missing: bool,
        complete_if_reached: bool,
    ) -> list[QuestView]:
        with self._sessionmaker() as session, session.begin():
            rows = list(
                session.scalars(
                    select(Quest).where(Quest.user_id == user_uuid, Quest.quest_date == quest_date)
                )
            )
            if not rows:
                if not create_if_missing:
                    return []
                rows = self._create_quest_set(session, user_uuid, quest_date)

            rows_by_kind = {row.kind.value: row for row in rows}
            progress_by_quest = self._load_or_create_progress(session, rows)
            counts = self._counts_for_date(session, user_uuid, quest_date)
            states = derive_progress(counts)

            views: list[QuestView] = []
            for definition, state in zip(QUEST_DEFINITIONS, states, strict=True):
                row = rows_by_kind[definition.kind]
                progress_row = progress_by_quest[row.id]
                if complete_if_reached and progress_row.completed_at is None and is_complete(state):
                    self._complete(session, user_uuid, row, progress_row, moment)
                views.append(
                    QuestView(
                        id=row.id,
                        kind=row.kind,
                        title=definition.title,
                        target=row.target,
                        progress=state.progress,
                        xp_reward=row.xp_reward,
                        completed_at=progress_row.completed_at,
                    )
                )
            session.flush()
            return views

    def _create_quest_set(
        self, session: Session, user_uuid: uuid.UUID, quest_date: date
    ) -> list[Quest]:
        """Insert today's three quests, tolerating a concurrent second creator."""
        rows: list[Quest] = []
        for definition in QUEST_DEFINITIONS:
            quest = Quest(
                user_id=user_uuid,
                quest_date=quest_date,
                kind=_KIND_BY_VALUE[definition.kind],
                target=definition.target,
                xp_reward=QUEST_XP,
            )
            try:
                with session.begin_nested():
                    session.add(quest)
                    session.flush()
            except IntegrityError as exc:
                if not _is_dedupe_violation(exc):
                    raise
                quest = session.scalars(
                    select(Quest).where(
                        Quest.user_id == user_uuid,
                        Quest.quest_date == quest_date,
                        Quest.kind == _KIND_BY_VALUE[definition.kind],
                    )
                ).one()
            rows.append(quest)
        return rows

    def _load_or_create_progress(
        self, session: Session, rows: list[Quest]
    ) -> dict[uuid.UUID, QuestProgress]:
        quest_ids = [row.id for row in rows]
        existing = {
            progress.quest_id: progress
            for progress in session.scalars(
                select(QuestProgress).where(QuestProgress.quest_id.in_(quest_ids))
            )
        }
        result: dict[uuid.UUID, QuestProgress] = {}
        for row in rows:
            progress = existing.get(row.id)
            if progress is None:
                progress = QuestProgress(quest_id=row.id)
                session.add(progress)
                session.flush()
            result[row.id] = progress
        return result

    def _counts_for_date(
        self, session: Session, user_uuid: uuid.UUID, quest_date: date
    ) -> dict[str, int]:
        sources = [XpSource(definition.source) for definition in QUEST_DEFINITIONS]
        rows = session.execute(
            select(XpEvent.source, func.count())
            .where(
                XpEvent.user_id == user_uuid,
                XpEvent.awarded_on == quest_date,
                XpEvent.source.in_(sources),
            )
            .group_by(XpEvent.source)
        ).all()
        return {source.value: count for source, count in rows}

    def _complete(
        self,
        session: Session,
        user_uuid: uuid.UUID,
        quest_row: Quest,
        progress_row: QuestProgress,
        moment: datetime,
    ) -> None:
        """Award exactly once, then stamp completion regardless of the award's outcome.

        See this module's docstring for why ``completed_at`` is set even on a
        failed/capped/duplicate award — completion describes the student's
        real activity, not whether the reward happened to post — and why
        this is the only attempt ever made for this quest.

        ``reward_event_id`` is only ever *set*, never cleared, here: a
        refused reward (capped, duplicate, or a swallowed award failure)
        leaves it at whatever it already was rather than writing ``None``.
        This matters under concurrency — two overlapping calls can both read
        this ``QuestProgress`` row before either commits, race
        :func:`award_xp_safely` (only one wins the dedupe), and then race
        each other's outer-transaction commit; unconditionally writing
        ``None`` on the losing call could commit *after* the winning call's
        correct ``reward_event_id`` and null it out.
        """
        result = award_xp_safely(
            self._xp_service,
            user_id=user_uuid,
            source=XpSource.quest_completed,
            dedupe_key=f"quest:{quest_row.id}",
            subject_code=None,
            seam="quest_completed",
        )
        progress_row.completed_at = moment
        if result is not None and result.awarded:
            progress_row.reward_event_id = result.event_id
        else:
            log.warning(
                "quest_reward_not_awarded",
                quest_id=str(quest_row.id),
                user_id=str(user_uuid),
                reason=(result.reason.value if result is not None and result.reason else None),
            )


__all__ = ["QuestDayView", "QuestService", "QuestView"]
