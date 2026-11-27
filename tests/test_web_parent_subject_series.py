"""``GET /api/parent/children/{id}/subjects/{code}`` series and goal (lane L11)."""

from __future__ import annotations

import math
import uuid
from typing import TYPE_CHECKING

import pytest

from lemely.core.schemas import ExamMetadata
from lemely.db.child_topic_activity_repo import TopicActivity
from lemely.db.models.enums import Role
from lemely.io.grade_boundaries import GradeBoundaryStore
from lemely.web.deps import get_child_topic_activity_reader
from tests.test_web_parent import (  # noqa: F401
    _auth_as,
    _link,
    _paper,
    _recent,
    _seed_subject,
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
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.db.student_profile_repo import StudentProfileService
    from lemely.io.history_store import HistoryStore


class _NoActivity:
    def activity_for(self, child_id, keys, *, now):  # type: ignore[no-untyped-def]
        return {k: TopicActivity() for k in keys}


@pytest.fixture(autouse=True)
def _stub_reader(client: TestClient) -> None:  # noqa: F811
    client.app.dependency_overrides[get_child_topic_activity_reader] = _NoActivity  # type: ignore[union-attr]


def _setup(sm: sessionmaker[Session]) -> tuple[object, object]:
    parent = _seed_user(sm, Role.parent)
    child = _seed_user(sm, Role.student, display_name="Omar")
    _link(sm, parent_id=parent, child_id=child)
    return parent, child


def test_series_group_by_paper_number_newest_series_first_oldest_point_first(
    client: TestClient,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _setup(pg_sessionmaker)
    for days, number, awarded in [(40, 2, 44), (30, 4, 45), (20, 2, 47), (10, 4, 61)]:
        history_store.append(
            str(child),
            _paper(
                student_id=child,
                paper_number=number,
                awarded=awarded,
                maximum=80,
                percentage=awarded / 80 * 100,
                grade="B",
                recorded_at=_recent(days_ago=days),
            ),
        )

    _auth_as(client, parent, Role.parent)
    body = client.get(f"/api/parent/children/{child}/subjects/0625").json()

    assert body["childName"] == "Omar"
    assert [s["paperNumber"] for s in body["series"]] == [4, 2]
    assert [p["awardedMarks"] for p in body["series"][0]["points"]] == [45, 61]
    assert body["series"][0]["maximumMarks"] == 80
    assert body["series"][0]["points"][0]["paperId"] == "0625/42"


def test_a_series_keeps_its_last_five_points(
    client: TestClient,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _setup(pg_sessionmaker)
    for i in range(7):
        history_store.append(
            str(child),
            _paper(student_id=child, awarded=40 + i, recorded_at=_recent(days_ago=30 - i)),
        )
    _auth_as(client, parent, Role.parent)
    points = client.get(f"/api/parent/children/{child}/subjects/0625").json()["series"][0]["points"]
    assert [p["awardedMarks"] for p in points] == [42, 43, 44, 45, 46]


def test_goal_is_a_star_without_a_target_and_the_line_comes_from_the_boundary_table(
    client: TestClient,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _setup(pg_sessionmaker)
    paper = _paper(
        student_id=child, paper_number=2, awarded=44, maximum=80, percentage=55.0, grade="C"
    )
    history_store.append(str(child), paper)

    _auth_as(client, parent, Role.parent)
    body = client.get(f"/api/parent/children/{child}/subjects/0625").json()

    boundaries, _ = GradeBoundaryStore().resolve(paper.metadata)
    expected = math.ceil(boundaries["A*"] / 100 * 80) if "A*" in boundaries else None
    assert (body["targetGrade"], body["goalGrade"]) == (None, "A*")
    assert body["series"][0]["goalLine"] == expected


def test_a_target_grade_becomes_the_goal(
    client: TestClient,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
    profile_service: StudentProfileService,  # noqa: F811
) -> None:
    parent, child = _setup(pg_sessionmaker)
    _seed_subject(pg_sessionmaker)
    profile_service.upsert_enrolment(child, "0625", target_grade="B")
    history_store.append(
        str(child),
        _paper(
            student_id=child, paper_number=2, awarded=44, maximum=80, percentage=55.0, grade="C"
        ),
    )

    _auth_as(client, parent, Role.parent)
    body = client.get(f"/api/parent/children/{child}/subjects/0625").json()

    # 0625 paper 2's subject-default B boundary is 57.82% -> 47 of 80 (see
    # tests/test_web_parent.py::test_subject_detail_reports_the_distance_to_the_next_grade_up).
    assert (body["targetGrade"], body["goalGrade"]) == ("B", "B")
    assert body["series"][0]["goalLine"] == 47


def test_goal_line_is_null_when_the_paper_cannot_award_the_goal(
    client: TestClient,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _setup(pg_sessionmaker)
    # 0625 paper 1 is Core: its fallback carries no A*.
    history_store.append(str(child), _paper(student_id=child, paper_number=1, grade="C"))
    _auth_as(client, parent, Role.parent)
    body = client.get(f"/api/parent/children/{child}/subjects/0625").json()
    meta = ExamMetadata(
        subject_code="0625",
        paper_number=1,
        paper_variant=2,
        session_month="May/June",
        session_year=2020,
    )
    assert "A*" not in GradeBoundaryStore().resolve(meta)[0]
    assert body["series"][0]["goalLine"] is None


def test_subject_topics_are_this_subject_only_and_old_fields_remain(
    client: TestClient,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _setup(pg_sessionmaker)
    history_store.append(str(child), _paper(student_id=child, topic="Waves"))
    history_store.append(str(child), _paper(student_id=child, subject_code="0580", topic="Vectors"))
    _auth_as(client, parent, Role.parent)
    body = client.get(f"/api/parent/children/{child}/subjects/0625").json()
    assert [t["topic"] for t in body["topics"]] == ["Waves"]
    for kept in ("papers", "predictedGrade", "boundaryDistance", "weakTopics", "subjectName"):
        assert kept in body


def test_no_papers_for_the_subject_is_still_404_with_its_detail(
    client: TestClient,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent, child = _setup(pg_sessionmaker)
    _auth_as(client, parent, Role.parent)
    res = client.get(f"/api/parent/children/{child}/subjects/0580")
    assert res.status_code == 404
    assert res.json()["detail"] == "No papers for subject 0580"


def test_subject_route_is_404_for_an_unlinked_child(
    client: TestClient,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    stranger = _seed_user(pg_sessionmaker, Role.student, display_name="Not Mine")
    _auth_as(client, parent, Role.parent)
    assert client.get(f"/api/parent/children/{stranger}/subjects/0625").status_code == 404


def test_subject_route_is_404_for_a_child_id_matching_no_user(
    client: TestClient,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    _auth_as(client, parent, Role.parent)
    res = client.get(f"/api/parent/children/{uuid.uuid4()}/subjects/0625")
    assert res.status_code == 404


def test_subject_route_is_422_for_a_malformed_child_id(
    client: TestClient,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    _auth_as(client, parent, Role.parent)
    assert client.get("/api/parent/children/not-a-uuid/subjects/0625").status_code == 422
