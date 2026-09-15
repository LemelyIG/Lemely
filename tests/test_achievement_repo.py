"""Tests for :mod:`lemely.db.achievement_repo` (D1).

Postgres-integration, via the `migrated_sessionmaker` fixture (real
`alembic upgrade head`, so the `mastery_events` table and its functional
unique index actually exist) — mirrors `tests/test_xp_repo.py`'s throwaway
database style for the seeding helpers.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import select

from lemely.core.history import PaperRecord
from lemely.core.schemas import ExamMetadata
from lemely.db.achievement_repo import AchievementService
from lemely.db.history_repo import DbHistoryStore
from lemely.db.leaderboard_repo import LeaderboardService
from lemely.db.models.engagement import MasteryEvent, XpEvent
from lemely.db.models.enums import MasteryKind, Role, XpSource
from lemely.db.models.users import User
from lemely.db.xp_repo import DEFAULT_ZONE, civil_date_in_zone, week_bounds

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

#: Seeded by migration `0024_reference_catalogue` — every throwaway database
#: already has this subject, so the tests below reuse it rather than
#: inserting a second row and hitting `uq_subjects_code`.
_SEEDED_SUBJECT_CODE = "0625"


def _make_student(session: Session, *, email: str = "student@example.com") -> uuid.UUID:
    user_id = uuid.uuid4()
    session.add(User(id=user_id, email=email, role=Role.student))
    return user_id


def _record(*, subject_code: str, grade: str, recorded_at: datetime) -> PaperRecord:
    return PaperRecord(
        student_id="placeholder",
        metadata=ExamMetadata(
            subject_code=subject_code,
            paper_number=1,
            paper_variant=1,
            session_month="May/June",
            session_year=2026,
        ),
        awarded_marks=80,
        maximum_marks=100,
        percentage=80.0,
        grade=grade,
        weak_areas=[],
        recorded_at=recorded_at.isoformat(),
    )


def test_evaluate_creates_a_subject_mastery_row_and_is_idempotent(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as session:
        student_id = _make_student(session)
    history_store = DbHistoryStore(migrated_sessionmaker)
    for i in range(3):
        history_store.append(
            str(student_id),
            _record(
                subject_code=_SEEDED_SUBJECT_CODE,
                grade="A",
                recorded_at=datetime(2026, 1, 1 + 7 * i, tzinfo=UTC),
            ),
        )

    leaderboard = LeaderboardService(migrated_sessionmaker)
    service = AchievementService(migrated_sessionmaker, history_store, leaderboard)

    rows = service.evaluate(student_id, now=datetime(2026, 1, 20, tzinfo=UTC))
    mastery_rows = [r for r in rows if r.kind is MasteryKind.subject_mastery]
    assert len(mastery_rows) == 1
    assert mastery_rows[0].subject_code == "0625"
    assert mastery_rows[0].period_key == "2026-01-15"

    # Re-evaluating does not insert a second row.
    rows_again = service.evaluate(student_id, now=datetime(2026, 1, 21, tzinfo=UTC))
    mastery_rows_again = [r for r in rows_again if r.kind is MasteryKind.subject_mastery]
    assert len(mastery_rows_again) == 1

    with migrated_sessionmaker() as session:
        count = session.scalar(
            select(MasteryEvent).where(
                MasteryEvent.user_id == student_id,
                MasteryEvent.kind == MasteryKind.subject_mastery,
            )
        )
        assert count is not None


def test_evaluate_creates_a_comeback_row(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker.begin() as session:
        student_id = _make_student(session)
    with migrated_sessionmaker.begin() as session:
        session.add(
            XpEvent(
                user_id=student_id,
                source=XpSource.paper_corrected,
                amount=20,
                awarded_on=datetime(2026, 1, 1, tzinfo=UTC).date(),
                dedupe_key="paper-1",
            )
        )
        session.add(
            XpEvent(
                user_id=student_id,
                source=XpSource.paper_corrected,
                amount=20,
                awarded_on=datetime(2026, 1, 20, tzinfo=UTC).date(),
                dedupe_key="paper-2",
            )
        )

    history_store = DbHistoryStore(migrated_sessionmaker)
    leaderboard = LeaderboardService(migrated_sessionmaker)
    service = AchievementService(migrated_sessionmaker, history_store, leaderboard)

    rows = service.evaluate(student_id, now=datetime(2026, 1, 21, tzinfo=UTC))
    comeback_rows = [r for r in rows if r.kind is MasteryKind.comeback]
    assert len(comeback_rows) == 1
    assert comeback_rows[0].subject_code is None
    assert comeback_rows[0].period_key == "2026-01-20"
    assert comeback_rows[0].evidence == {"gap_days": 19, "returned_on": "2026-01-20"}

    # Idempotent.
    rows_again = service.evaluate(student_id, now=datetime(2026, 1, 22, tzinfo=UTC))
    assert len([r for r in rows_again if r.kind is MasteryKind.comeback]) == 1


def test_evaluate_creates_a_weekly_top3_row_from_the_previous_complete_week(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    moment = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
    today = civil_date_in_zone(moment, zone=DEFAULT_ZONE)
    week_start, _week_end = week_bounds(today)
    previous_week_start = week_start - timedelta(days=7)

    with migrated_sessionmaker.begin() as session:
        student_id = _make_student(session)
    with migrated_sessionmaker.begin() as session:
        session.add(
            XpEvent(
                user_id=student_id,
                source=XpSource.paper_corrected,
                amount=50,
                awarded_on=previous_week_start + timedelta(days=1),
                dedupe_key="award-1",
            )
        )

    history_store = DbHistoryStore(migrated_sessionmaker)
    leaderboard = LeaderboardService(migrated_sessionmaker)
    service = AchievementService(migrated_sessionmaker, history_store, leaderboard)

    rows = service.evaluate(student_id, now=moment)
    weekly_rows = [r for r in rows if r.kind is MasteryKind.weekly_top3]
    assert len(weekly_rows) == 1
    assert weekly_rows[0].subject_code is None
    assert weekly_rows[0].period_key == previous_week_start.isoformat()
    assert weekly_rows[0].evidence["scope"] == "global"
    assert weekly_rows[0].evidence["rank"] == 1

    # Idempotent across a second evaluate the same week.
    rows_again = service.evaluate(student_id, now=moment + timedelta(hours=1))
    assert len([r for r in rows_again if r.kind is MasteryKind.weekly_top3]) == 1


def test_list_never_evaluates(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker.begin() as session:
        student_id = _make_student(session)
    history_store = DbHistoryStore(migrated_sessionmaker)
    for i in range(3):
        history_store.append(
            str(student_id),
            _record(
                subject_code=_SEEDED_SUBJECT_CODE,
                grade="A",
                recorded_at=datetime(2026, 1, 1 + 7 * i, tzinfo=UTC),
            ),
        )

    leaderboard = LeaderboardService(migrated_sessionmaker)
    service = AchievementService(migrated_sessionmaker, history_store, leaderboard)

    assert service.list(student_id) == []
    service.evaluate(student_id, now=datetime(2026, 1, 20, tzinfo=UTC))
    assert len(service.list(student_id)) == 1
