"""``AchievementService`` — lazy evaluation of the three D1 triggers (`mastery_events`).

Wires ``lemely.core.achievements``'s pure rules to real data (history,
leaderboards, XP events) and persists what they detect. There is exactly one
writer of ``mastery_events`` — :meth:`AchievementService.evaluate` — and it
is only ever called from ``GET /api/student/achievements``
(:mod:`lemely.web.routers.achievements`), right before
:meth:`AchievementService.list`. No scheduled sweep, no other write path:
an achievement is detected the moment someone asks to see them, from data
every other read-only surface already serves.

**Idempotency lives at the database** (migration ``0037_mastery_events``'s
functional unique index), not in this module's bookkeeping:
:meth:`evaluate` recomputes every candidate the rules currently support and
speculatively inserts each one inside its own savepoint, exactly the
``xp_repo.XpService.award`` pattern for dedupe (D5.1 §8) — a violation of
``uq_mastery_events_user_kind_subject_period`` means "already earned" and is
swallowed; any other ``IntegrityError`` keeps propagating.

**``weekly_top3`` reuses ``LeaderboardService.board``'s ``previous_rank``**
(P5.9/D1a) rather than re-deriving "the previous complete week" from
``xp_events`` directly — the same reasoning ``lemely.web.deps``'s comment
about not duplicating the week-bounds engine gives for every other caller.
Global scope is checked first, then every class the student is enrolled in
(ordered by class id for a stable result); the first board with
``previous_rank <= 3`` wins, matching the unique index's shape — only one
``weekly_top3`` row can exist per week regardless of how many boards
qualified, so this module picks one deterministically rather than reporting
every board that did.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

import structlog
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from lemely.core.achievements import (
    EvidenceValue,
    GradedPaper,
    MasteryCandidate,
    WeeklyRank,
    comeback_candidates,
    subject_mastery_candidates,
    weekly_top3_candidate,
)
from lemely.core.history import grade_bearing
from lemely.db.leaderboard_repo import LeaderboardError, LeaderboardScope, LeaderboardService
from lemely.db.models.engagement import MasteryEvent, XpEvent
from lemely.db.models.enums import MasteryKind
from lemely.db.models.orgs import ClassEnrollment

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.core.history import HistoryStoreProtocol

log = structlog.get_logger(__name__)

#: The functional unique index migration ``0037_mastery_events`` creates.
#: Only an ``IntegrityError`` naming exactly this index is treated as the
#: idempotent "already earned" no-op — see this module's docstring.
_DEDUPE_INDEX_NAME = "uq_mastery_events_user_kind_subject_period"

#: Postgres SQLSTATE for a foreign-key violation. `mastery_events.subject_code`'s
#: FK (migration ``0037_mastery_events``) is not given an explicit constraint
#: name the way the dedupe index is, so an unknown-subject insert is
#: recognised by *what* it is (this code) rather than by name.
_FOREIGN_KEY_VIOLATION_SQLSTATE = "23503"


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
    """``True`` only for a violation of ``uq_mastery_events_user_kind_subject_period``.

    Any other ``IntegrityError`` (a foreign-key violation from an unknown
    ``subject_code``, for instance) must keep propagating — see
    ``lemely.db.xp_repo._is_dedupe_violation``, the pattern this mirrors.
    """
    orig = getattr(exc, "orig", None)
    diag = getattr(orig, "diag", None)
    constraint_name = getattr(diag, "constraint_name", None)
    return constraint_name == _DEDUPE_INDEX_NAME


def _is_subject_fk_violation(exc: IntegrityError, candidate: MasteryCandidate) -> bool:
    """``True`` for a ``subject_code`` foreign-key violation on this specific candidate.

    Guards on both the SQLSTATE (a foreign-key violation, not some other
    integrity error) and ``candidate.subject_code is not None`` (only
    ``subject_mastery`` ever supplies one) — a defensive belt-and-braces
    check so a coincidental foreign-key violation on a *different* column
    (``user_id``, which should never happen from this read path) still
    propagates instead of being silently swallowed as "unknown subject".
    """
    if candidate.subject_code is None:
        return False
    orig = getattr(exc, "orig", None)
    sqlstate = getattr(orig, "sqlstate", None)
    return sqlstate == _FOREIGN_KEY_VIOLATION_SQLSTATE


@dataclass(frozen=True, slots=True)
class MasteryEventRow:
    """One persisted achievement, as read back from ``mastery_events``."""

    id: uuid.UUID
    kind: MasteryKind
    subject_code: str | None
    period_key: str
    earned_at: datetime
    evidence: dict[str, EvidenceValue]


# Type aliases for use inside `AchievementService`, whose own `list` method
# would otherwise shadow the builtin `list[...]` in every method defined
# after it in the class body (a real, if obscure, Python name-resolution
# gotcha for a class that has a method named the same as a builtin type).
_MasteryEventRows = list[MasteryEventRow]
_MasteryCandidates = list[MasteryCandidate]


def _previous_week_bounds(week_start: date) -> tuple[date, date]:
    """Monday..Sunday of the ISO week immediately before ``week_start``."""
    previous_start = week_start - timedelta(days=7)
    previous_end = week_start - timedelta(days=1)
    return previous_start, previous_end


class AchievementService:
    """Detect and persist the three D1 achievements for one student at a time."""

    def __init__(
        self,
        sessionmaker: sessionmaker[Session],
        history_store: HistoryStoreProtocol,
        leaderboard_service: LeaderboardService,
        *,
        now: Callable[[], datetime] = _utcnow,
    ) -> None:
        """Wire the service to a session factory, the history store, and the leaderboard."""
        self._sessionmaker = sessionmaker
        self._history_store = history_store
        self._leaderboard = leaderboard_service
        self._now = now

    def evaluate(
        self, user_id: uuid.UUID | str, *, now: datetime | None = None
    ) -> _MasteryEventRows:
        """Detect every currently-qualifying achievement and insert the new ones.

        Idempotent: re-running this against unchanged history inserts
        nothing new (see this module's docstring). Always returns the
        student's full, current list — the same shape :meth:`list` returns —
        so a caller never has to call both.

        **``earned_at`` is the underlying event's date, not detection time.**
        :meth:`_insert_if_new` sets it from ``candidate.earned_on`` — the
        qualifying paper's recorded date, the previous week's Sunday, or the
        return date, per kind — not from ``now``/the moment this method
        runs. A history record from six months ago that only qualifies today
        (because the student only just opened the achievements screen) is
        stored with that six-month-old date, deliberately: it is the more
        informative reading of "when did this actually happen", and the web
        kit (:mod:`web/src/components/ui/sticker-badge.tsx`) renders it as an
        absolute date for exactly that reason, never a relative "N months
        ago" that would misreport how recently the achievement was detected.
        """
        user_uuid = _as_uuid(user_id)
        moment = now if now is not None else self._now()

        candidates: list[MasteryCandidate] = [
            *self._subject_mastery_candidates(user_uuid),
            *self._comeback_candidates(user_uuid),
        ]
        weekly = self._weekly_top3_candidate(user_uuid, moment)
        if weekly is not None:
            candidates.append(weekly)

        with self._sessionmaker() as session:
            for candidate in candidates:
                self._insert_if_new(session, user_uuid, candidate)
            session.commit()

        return self.list(user_uuid)

    def list(self, user_id: uuid.UUID | str) -> _MasteryEventRows:
        """Return every achievement already earned, newest first. Never evaluates."""
        user_uuid = _as_uuid(user_id)
        with self._sessionmaker() as session:
            rows = session.scalars(
                select(MasteryEvent)
                .where(MasteryEvent.user_id == user_uuid)
                .order_by(MasteryEvent.earned_at.desc())
            ).all()
            return [
                MasteryEventRow(
                    id=row.id,
                    kind=row.kind,
                    subject_code=row.subject_code,
                    period_key=row.period_key,
                    earned_at=row.earned_at,
                    evidence=row.evidence,
                )
                for row in rows
            ]

    def _subject_mastery_candidates(self, user_uuid: uuid.UUID) -> _MasteryCandidates:
        history = self._history_store.load(str(user_uuid))
        papers = [
            GradedPaper(
                subject_code=record.metadata.subject_code,
                grade=record.grade,
                recorded_on=datetime.fromisoformat(record.recorded_at).date(),
            )
            for record in grade_bearing(history.records)
        ]
        return subject_mastery_candidates(papers)

    def _weekly_top3_candidate(
        self, user_uuid: uuid.UUID, moment: datetime
    ) -> MasteryCandidate | None:
        """The `weekly_top3` candidate for the one previous, complete week — or `None`.

        **Known, accepted limitation: single-week lookback, not a retroactive
        scan.** Unlike `subject_mastery`/`comeback` (whose candidate
        functions scan the student's *entire* history every time they run),
        this method only ever asks about the ISO week immediately before
        `moment` (`_weekly_rank`'s `_previous_week_bounds`). A student who
        ranked top-3 in week N but never opens the achievements screen
        during week N+1 has no later opportunity to earn that badge — by
        week N+2, week N is no longer "the previous week" and this method
        never looks at it again. This is evaluate-on-read (D1's Interfaces)
        combined with a one-week lookback, not a bug: a full retroactive
        scan across every past week is real additional work (querying
        historical leaderboard standings the current `LeaderboardService`
        API does not expose) that this fix-up pass deliberately does not
        attempt. If this gap turns out to matter in practice, the fix
        belongs in a dedicated task, not a rushed change here.
        """
        boards: list[WeeklyRank] = []

        global_board = self._weekly_rank(user_uuid, LeaderboardScope.global_, None, moment)
        if global_board is not None:
            boards.append(global_board)

        with self._sessionmaker() as session:
            class_ids = session.scalars(
                select(ClassEnrollment.class_id).where(ClassEnrollment.student_id == user_uuid)
            ).all()

        for class_id in sorted(class_ids, key=str):
            class_board = self._weekly_rank(user_uuid, LeaderboardScope.class_, class_id, moment)
            if class_board is not None:
                boards.append(class_board)

        return weekly_top3_candidate(boards)

    def _weekly_rank(
        self,
        user_uuid: uuid.UUID,
        scope: LeaderboardScope,
        class_id: uuid.UUID | None,
        moment: datetime,
    ) -> WeeklyRank | None:
        """One board's :class:`WeeklyRank`, or ``None`` when it has nothing to offer.

        ``None`` covers every reason the board can't back a candidate: the
        service raised (unranked-scope errors — see :class:`LeaderboardError`),
        the board came back ``status="unavailable"``, or the viewer has no
        rank at all this week. All three collapse to the same "this board
        contributes nothing" outcome for :func:`weekly_top3_candidate`.
        """
        try:
            result = self._leaderboard.board(user_uuid, scope, class_id=class_id, now=moment)
        except LeaderboardError:
            return None
        if result.status != "ok" or result.viewer is None:
            return None
        prev_start, prev_end = _previous_week_bounds(result.week_start)
        scope_label = "global" if scope is LeaderboardScope.global_ else "class"
        scope_id = str(class_id) if class_id is not None else None
        return WeeklyRank(scope_label, scope_id, result.viewer.previous_rank, prev_start, prev_end)

    def _comeback_candidates(self, user_uuid: uuid.UUID) -> _MasteryCandidates:
        with self._sessionmaker() as session:
            awarded_on_dates = session.scalars(
                select(XpEvent.awarded_on).where(XpEvent.user_id == user_uuid).distinct()
            ).all()
        return comeback_candidates(list(awarded_on_dates))

    def _insert_if_new(
        self, session: Session, user_uuid: uuid.UUID, candidate: MasteryCandidate
    ) -> None:
        event = MasteryEvent(
            user_id=user_uuid,
            kind=MasteryKind(candidate.kind),
            subject_code=candidate.subject_code,
            period_key=candidate.period_key,
            earned_at=datetime.combine(candidate.earned_on, datetime.min.time(), tzinfo=UTC),
            evidence=candidate.evidence,
        )
        try:
            with session.begin_nested():
                session.add(event)
                session.flush()
        except IntegrityError as exc:
            if _is_dedupe_violation(exc):
                return
            if _is_subject_fk_violation(exc, candidate):
                # A history/leaderboard/XP record referenced a subject_code
                # that no longer exists in `subjects` — this one candidate
                # cannot be inserted, but the read path must not 500 for
                # every other candidate/kind just because one subject is
                # unknown. Log and move on; the caller's loop continues.
                log.warning(
                    "mastery_event_unknown_subject_skipped",
                    user_id=str(user_uuid),
                    subject_code=candidate.subject_code,
                    kind=candidate.kind,
                )
                return
            raise


__all__ = ["AchievementService", "MasteryEventRow"]
