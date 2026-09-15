"""Tests for :mod:`lemely.db.quest_repo` (D1c).

Postgres-integration, via the `migrated_sessionmaker` fixture (real `alembic
upgrade head`, so `quests`/`quest_progress` and the `quest_completed` enum
value actually exist) — mirrors `tests/test_achievement_repo.py`'s style.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import select

from lemely.core.quests import QUEST_XP
from lemely.db.models.engagement import Quest, XpEvent
from lemely.db.models.enums import Role, XpSource
from lemely.db.models.users import User
from lemely.db.quest_repo import QuestService
from lemely.db.xp_repo import DEFAULT_ZONE, XpService

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

_NOON_UTC = datetime(2026, 1, 20, 12, 0, 0, tzinfo=UTC)


def _make_student(session: Session, *, email: str = "student@example.com") -> uuid.UUID:
    user_id = uuid.uuid4()
    session.add(User(id=user_id, email=email, role=Role.student))
    return user_id


def _award(
    sm: sessionmaker[Session], student_id: uuid.UUID, source: XpSource, *, dedupe_key: str
) -> None:
    xp_service = XpService(sm, now=lambda: _NOON_UTC)
    result = xp_service.award(student_id, source, dedupe_key)
    assert result.awarded, f"expected {source} to award, got {result}"


def test_today_creates_exactly_three_quests_one_per_kind(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as session:
        student_id = _make_student(session)

    xp_service = XpService(migrated_sessionmaker, now=lambda: _NOON_UTC)
    quest_service = QuestService(migrated_sessionmaker, xp_service, now=lambda: _NOON_UTC)

    quests = quest_service.today(student_id, now=_NOON_UTC)

    assert len(quests) == 3
    assert {q.kind.value for q in quests} == {"mark_paper", "review_cards", "complete_practice"}
    assert all(q.progress == 0 for q in quests)
    assert all(q.completed_at is None for q in quests)
    assert all(q.xp_reward == QUEST_XP for q in quests)


def test_two_reads_the_same_day_return_the_same_three_rows(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as session:
        student_id = _make_student(session)

    xp_service = XpService(migrated_sessionmaker, now=lambda: _NOON_UTC)
    quest_service = QuestService(migrated_sessionmaker, xp_service, now=lambda: _NOON_UTC)

    first = quest_service.today(student_id, now=_NOON_UTC)
    second = quest_service.today(student_id, now=_NOON_UTC)

    assert {q.id for q in first} == {q.id for q in second}
    with migrated_sessionmaker() as session:
        rows = session.scalars(select(Quest).where(Quest.user_id == student_id)).all()
        assert len(rows) == 3


def test_crossing_midnight_in_the_users_zone_creates_a_new_set(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as session:
        student_id = _make_student(session)

    xp_service = XpService(migrated_sessionmaker, now=lambda: _NOON_UTC, zone=DEFAULT_ZONE)
    quest_service = QuestService(
        migrated_sessionmaker, xp_service, now=lambda: _NOON_UTC, zone=DEFAULT_ZONE
    )

    day_one = datetime(2026, 1, 20, 22, 0, 0, tzinfo=UTC)  # late evening Cairo
    day_two = datetime(2026, 1, 21, 22, 0, 0, tzinfo=UTC)  # next civil day, Cairo

    first = quest_service.today(student_id, now=day_one)
    second = quest_service.today(student_id, now=day_two)

    assert {q.id for q in first}.isdisjoint({q.id for q in second})
    with migrated_sessionmaker() as session:
        rows = session.scalars(select(Quest).where(Quest.user_id == student_id)).all()
        assert len(rows) == 6


def test_reaching_target_completes_and_awards_exactly_once(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as session:
        student_id = _make_student(session)

    xp_service = XpService(migrated_sessionmaker, now=lambda: _NOON_UTC)
    quest_service = QuestService(migrated_sessionmaker, xp_service, now=lambda: _NOON_UTC)

    # Generate today's set first, then earn the mark_paper quest's activity.
    quest_service.today(student_id, now=_NOON_UTC)
    _award(migrated_sessionmaker, student_id, XpSource.paper_corrected, dedupe_key="paper-1")

    second_read = quest_service.today(student_id, now=_NOON_UTC)
    mark_paper = next(q for q in second_read if q.kind.value == "mark_paper")
    assert mark_paper.progress == 1
    assert mark_paper.completed_at is not None

    with migrated_sessionmaker() as session:
        reward_events = session.scalars(
            select(XpEvent).where(
                XpEvent.user_id == student_id, XpEvent.source == XpSource.quest_completed
            )
        ).all()
    assert len(reward_events) == 1
    assert reward_events[0].amount == QUEST_XP
    assert reward_events[0].dedupe_key == f"quest:{mark_paper.id}"

    # A third read must not award a second time.
    third_read = quest_service.today(student_id, now=_NOON_UTC)
    mark_paper_again = next(q for q in third_read if q.kind.value == "mark_paper")
    assert mark_paper_again.completed_at == mark_paper.completed_at

    with migrated_sessionmaker() as session:
        reward_events_again = session.scalars(
            select(XpEvent).where(
                XpEvent.user_id == student_id, XpEvent.source == XpSource.quest_completed
            )
        ).all()
    assert len(reward_events_again) == 1


def test_quest_completed_xp_is_excluded_from_every_progress_count(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """Earning `quest_completed` XP must never itself count towards a quest (D1c behaviour 1)."""
    with migrated_sessionmaker.begin() as session:
        student_id = _make_student(session)

    xp_service = XpService(migrated_sessionmaker, now=lambda: _NOON_UTC)
    quest_service = QuestService(migrated_sessionmaker, xp_service, now=lambda: _NOON_UTC)

    quests = quest_service.today(student_id, now=_NOON_UTC)
    fake_quest_id = quests[0].id
    _award(
        migrated_sessionmaker,
        student_id,
        XpSource.quest_completed,
        dedupe_key=f"quest:{fake_quest_id}",
    )

    reread = quest_service.today(student_id, now=_NOON_UTC)
    assert all(q.progress == 0 for q in reread)


def test_history_does_not_backfill_a_day_that_was_never_read(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """No quest set exists for a day nobody read while it was "today" (D1c behaviour 4)."""
    with migrated_sessionmaker.begin() as session:
        student_id = _make_student(session)

    xp_service = XpService(migrated_sessionmaker, now=lambda: _NOON_UTC)
    quest_service = QuestService(migrated_sessionmaker, xp_service, now=lambda: _NOON_UTC)

    days = quest_service.history(student_id, days=3, now=_NOON_UTC)

    assert len(days) == 3
    assert len(days[0].quests) == 3  # today: lazily generated
    assert days[1].quests == []  # yesterday: never read, never backfilled
    assert days[2].quests == []  # the day before: same


def test_history_does_not_complete_or_award_a_past_day(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """A past day's quest condition being met must never be completed/awarded by `history()`.

    Regression for the phase-d-task3-review HIGH finding: `history()` used to
    reach the same completion branch as a live `today()` read for every day
    in its window, silently completing and awarding a stale, unrelated
    quest the moment a student opened a `?days=` view on a later day.
    """
    with migrated_sessionmaker.begin() as session:
        student_id = _make_student(session)

    xp_service = XpService(migrated_sessionmaker, now=lambda: _NOON_UTC)
    quest_service = QuestService(migrated_sessionmaker, xp_service, now=lambda: _NOON_UTC)

    day_one = datetime(2026, 1, 20, 12, 0, 0, tzinfo=UTC)
    day_two = datetime(2026, 1, 21, 12, 0, 0, tzinfo=UTC)

    # Day one: generate the set, then satisfy mark_paper's condition, but
    # never read the quests again while day one is still "today" — so it's
    # never completed live.
    day_one_quests = quest_service.today(student_id, now=day_one)
    mark_paper_id = next(q.id for q in day_one_quests if q.kind.value == "mark_paper")
    day_one_xp_service = XpService(migrated_sessionmaker, now=lambda: day_one)
    award_result = day_one_xp_service.award(
        student_id, XpSource.paper_corrected, dedupe_key="paper-1"
    )
    assert award_result.awarded

    # Day two: a passive `?days=2` read (e.g. Profile) covers day one in its
    # window.
    days = quest_service.history(student_id, days=2, now=day_two)
    day_one_view = next(d for d in days if d.quest_date == day_one.date())
    mark_paper_view = next(q for q in day_one_view.quests if q.kind.value == "mark_paper")

    assert mark_paper_view.progress == 1, "progress derivation from xp_events is unaffected"
    assert mark_paper_view.completed_at is None, "a history() read must never complete a past day"

    with migrated_sessionmaker() as session:
        reward_events = session.scalars(
            select(XpEvent).where(
                XpEvent.user_id == student_id, XpEvent.source == XpSource.quest_completed
            )
        ).all()
        assert reward_events == [], "a history() read must never award XP for a past day"

        from lemely.db.models.engagement import QuestProgress

        progress_row = session.get(QuestProgress, mark_paper_id)
        assert progress_row is not None
        assert progress_row.completed_at is None
        assert progress_row.reward_event_id is None


def test_history_reports_todays_set_first(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker.begin() as session:
        student_id = _make_student(session)

    xp_service = XpService(migrated_sessionmaker, now=lambda: _NOON_UTC)
    quest_service = QuestService(migrated_sessionmaker, xp_service, now=lambda: _NOON_UTC)

    today_quests = quest_service.today(student_id, now=_NOON_UTC)
    days = quest_service.history(student_id, days=2, now=_NOON_UTC)

    assert days[0].quest_date == _NOON_UTC.date()
    assert {q.id for q in days[0].quests} == {q.id for q in today_quests}
