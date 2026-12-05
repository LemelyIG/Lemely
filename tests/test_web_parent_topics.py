"""``GET /api/parent/children/{id}/weaknesses`` ranked topics (lane L11).

Reuses ``tests/test_web_parent.py``'s Postgres fixtures and seed helpers. The
activity reader is stubbed so these tests pin the router's mapping; the reader
itself is covered by ``tests/test_child_topic_activity_repo.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from lemely.core.schemas import WeakArea
from lemely.db.child_topic_activity_repo import TopicActivity, TopicAssignment
from lemely.db.history_repo import DbHistoryStore
from lemely.db.models.attempts import Attempt, QuestionResult
from lemely.db.models.enums import AttemptOrigin, ConfidenceBand, MarkerSource, Role
from lemely.web.deps import get_child_topic_activity_reader, get_history_store
from tests.test_web_parent import (  # noqa: F401
    _auth_as,
    _link,
    _paper,
    _quiz,
    _recent,
    _seed_user,
    class_service,
    client,
    history_store,
    parent_link_service,
    pg_sessionmaker,
    profile_service,
    settings,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.history_store import HistoryStore


class StubReader:
    def __init__(self, by_key: dict[tuple[str, str], TopicActivity]) -> None:
        self.by_key = by_key
        self.calls: list[tuple[str, list[tuple[str, str]]]] = []

    def activity_for(
        self, child_id: str, keys: Iterable[tuple[str, str]], *, now: datetime
    ) -> dict[tuple[str, str], TopicActivity]:
        wanted = list(keys)
        self.calls.append((str(child_id), wanted))
        return {k: self.by_key.get(k, TopicActivity()) for k in wanted}


@pytest.fixture
def stub_reader(client: TestClient) -> StubReader:  # noqa: F811
    reader = StubReader({})
    client.app.dependency_overrides[get_child_topic_activity_reader] = lambda: reader  # type: ignore[union-attr]
    return reader


def _areas(*pairs: tuple[str, int]) -> list[WeakArea]:
    return [
        WeakArea(
            topic=t, lost_marks=lost, maximum_marks=10, accuracy=1 - lost / 10, question_ids=["1"]
        )
        for t, lost in pairs
    ]


def test_topics_rank_by_marks_lost_with_subject_names_and_doing(
    client: TestClient,  # noqa: F811
    stub_reader: StubReader,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    child = _seed_user(pg_sessionmaker, Role.student, display_name="Omar")
    _link(pg_sessionmaker, parent_id=parent, child_id=child)
    paper = _paper(student_id=child, recorded_at=_recent(days_ago=4))
    history_store.append(
        str(child), paper.model_copy(update={"weak_areas": _areas(("Vectors", 6), ("Waves", 2))})
    )
    due = datetime(2026, 11, 20, 9, tzinfo=UTC)
    stub_reader.by_key[("0625", "Vectors")] = TopicActivity(
        in_plan_this_week=True,
        flashcards_due=3,
        assignment=TopicAssignment(teacher_name="Ms Adel", due_at=due),
    )

    _auth_as(client, parent, Role.parent)
    body = client.get(f"/api/parent/children/{child}/weaknesses").json()

    assert body["displayName"] == "Omar"
    assert body["paperCount"] == 1
    assert [t["topic"] for t in body["topics"]] == ["Vectors", "Waves"]
    vectors = body["topics"][0]
    assert vectors["subjectCode"] == "0625"
    assert vectors["subjectName"] == "Physics"
    assert vectors["lostMarks"] == 6
    assert vectors["basisPapers"] == 1
    assert vectors["trend"] == "same"
    assert vectors["papers"] == [
        {"paperId": "0625/12", "recordedAt": paper.recorded_at, "lostMarks": 6}
    ]
    assert vectors["doing"] == {
        "practisedThisWeek": 0,
        "practiceAwarded": 0,
        "practiceMaximum": 0,
        "inPlanThisWeek": True,
        "flashcardsDue": 3,
        "assignment": {"teacherName": "Ms Adel", "dueAt": "2026-11-20T09:00:00Z"},
    }
    assert stub_reader.calls == [(str(child), [("0625", "Vectors"), ("0625", "Waves")])]


def test_practice_this_week_comes_from_quiz_records(
    client: TestClient,  # noqa: F811
    stub_reader: StubReader,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    child = _seed_user(pg_sessionmaker, Role.student)
    _link(pg_sessionmaker, parent_id=parent, child_id=child)
    history_store.append(
        str(child), _paper(student_id=child, topic="Vectors", recorded_at=_recent(days_ago=9))
    )
    history_store.append(
        str(child), _quiz(student_id=child, topic="Vectors", recorded_at=_recent(days_ago=1))
    )

    _auth_as(client, parent, Role.parent)
    doing = client.get(f"/api/parent/children/{child}/weaknesses").json()["topics"][0]["doing"]
    assert (doing["practisedThisWeek"], doing["practiceAwarded"], doing["practiceMaximum"]) == (
        1,
        6,
        10,
    )


def test_a_perfect_quiz_without_weak_areas_counts_on_the_parent_route(
    client: TestClient,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    child = _seed_user(pg_sessionmaker, Role.student)
    _link(pg_sessionmaker, parent_id=parent, child_id=child)
    history = DbHistoryStore(pg_sessionmaker)
    client.app.dependency_overrides[get_history_store] = lambda: history  # type: ignore[union-attr]
    history.append(str(child), _paper(student_id=child, topic="Vectors"))
    history.append(
        str(child),
        _quiz(student_id=child, maximum=10, percentage=100).model_copy(update={"weak_areas": []}),
    )
    with pg_sessionmaker.begin() as session:
        quiz = session.scalars(
            select(Attempt).where(Attempt.user_id == child, Attempt.origin == AttemptOrigin.quiz)
        ).one()
        for question_id, topic, marks in [("q1", "Vectors", 6), ("q2", "Waves", 4)]:
            session.add(
                QuestionResult(
                    attempt_id=quiz.id,
                    question_id=question_id,
                    awarded_marks=marks,
                    maximum_marks=marks,
                    confidence_band=ConfidenceBand.high,
                    confidence_score=1,
                    marker_source=MarkerSource.ai,
                    topic=topic,
                )
            )

    _auth_as(client, parent, Role.parent)
    response = client.get(f"/api/parent/children/{child}/weaknesses")
    assert response.status_code == 200
    doing = response.json()["topics"][0]["doing"]
    assert (doing["practisedThisWeek"], doing["practiceAwarded"], doing["practiceMaximum"]) == (
        1,
        6,
        6,
    )


def test_weak_topics_stay_on_the_wire_unchanged(
    client: TestClient,  # noqa: F811
    stub_reader: StubReader,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    child = _seed_user(pg_sessionmaker, Role.student)
    _link(pg_sessionmaker, parent_id=parent, child_id=child)
    history_store.append(str(child), _paper(student_id=child))

    _auth_as(client, parent, Role.parent)
    body = client.get(f"/api/parent/children/{child}/weaknesses").json()
    assert body["weakTopics"] == [
        {"topic": "Thermal physics", "lostMarks": 4, "maximumMarks": 10, "accuracy": 0.6}
    ]


def test_no_history_reads_as_zero_papers_and_no_topics(
    client: TestClient,  # noqa: F811
    stub_reader: StubReader,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    child = _seed_user(pg_sessionmaker, Role.student)
    _link(pg_sessionmaker, parent_id=parent, child_id=child)

    _auth_as(client, parent, Role.parent)
    body = client.get(f"/api/parent/children/{child}/weaknesses").json()
    assert (body["paperCount"], body["topics"], stub_reader.calls) == (0, [], [])


def test_unlinked_child_is_404_before_any_activity_read(
    client: TestClient,  # noqa: F811
    stub_reader: StubReader,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    stranger = _seed_user(pg_sessionmaker, Role.student)
    history_store.append(str(stranger), _paper(student_id=stranger))

    _auth_as(client, parent, Role.parent)
    assert client.get(f"/api/parent/children/{stranger}/weaknesses").status_code == 404
    assert stub_reader.calls == []
