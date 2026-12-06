"""Route tests for the L3 practice-run endpoints (/api/student/practice/{id}/...).

The run, flag and summary routes only; the removed check routes are pinned in
``tests/test_practice_check_removed.py``.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from lemely.db.class_repo import ClassService
from lemely.db.models.enums import Role
from lemely.db.practice_run_repo import PracticeRunService
from lemely.db.quiz_taking_repo import QuizTakingService
from lemely.db.xp_repo import XpService
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_practice_run_service,
    get_quiz_taking_service,
    get_xp_service,
)
from tests import practice_run_fixtures as _fixtures
from tests.practice_run_fixtures import seed_practice_set, seed_user

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

    from tests.practice_run_fixtures import SeededSet

# Re-exported by attribute: a plain import makes every `pg_sessionmaker`
# parameter an F811 redefinition (same convention as test_practice_run_repo).
pg_sessionmaker = _fixtures.pg_sessionmaker


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app()
    yield TestClient(app)
    app.dependency_overrides.clear()


def _wire(client: TestClient, sm: sessionmaker[Session], user_id: uuid.UUID) -> PracticeRunService:
    service = PracticeRunService(sm)
    overrides = client.app.dependency_overrides  # type: ignore[union-attr]
    overrides[get_practice_run_service] = lambda: service
    overrides[get_quiz_taking_service] = lambda: QuizTakingService(sm, ClassService(sm))
    overrides[get_xp_service] = lambda: XpService(sm)
    overrides[get_auth_context] = lambda: AuthContext(user_id=str(user_id), role=Role.student.value)
    return service


def _base(seeded: SeededSet) -> str:
    return f"/api/student/practice/{seeded.assignment_id}"


def test_run_payload_has_no_answer_key_and_creates_the_submission(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _wire(client, pg_sessionmaker, seeded.student_id)
    res = client.get(f"{_base(seeded)}/run")
    assert res.status_code == 200
    body = res.json()
    assert body["submissionStatus"] in {"not_started", "in_progress"}
    assert [q["position"] for q in body["questions"]] == [1, 2]
    for q in body["questions"]:
        assert not {"mcqAnswer", "markSchemePoints", "modelAnswer", "check"} & set(q)
    assert body["resumeIndex"] == 0


def test_other_students_and_unknown_ids_are_refused_without_data(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    stranger = seed_user(pg_sessionmaker)
    _wire(client, pg_sessionmaker, stranger)
    for path in ("/run", "/summary"):
        res = client.get(f"{_base(seeded)}{path}")
        assert res.status_code == 403, path
        assert "questions" not in res.json()
    res = client.put(f"{_base(seeded)}/questions/{seeded.mcq_ref}/flag", json={"flagged": True})
    assert res.status_code == 403
    assert client.get(f"/api/student/practice/{uuid.uuid4()}/run").status_code == 404
    assert client.get("/api/student/practice/not-a-uuid/summary").status_code in {404, 422}


def test_a_teacher_cannot_reach_the_routes(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    teacher = seed_user(pg_sessionmaker, Role.teacher)
    _wire(client, pg_sessionmaker, teacher)
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(teacher), role=Role.teacher.value
    )
    assert client.get(f"{_base(seeded)}/run").status_code == 403


def test_flag_round_trips_through_the_run(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _wire(client, pg_sessionmaker, seeded.student_id)
    client.get(f"{_base(seeded)}/run")
    res = client.put(f"{_base(seeded)}/questions/{seeded.typed_ref}/flag", json={"flagged": True})
    assert res.status_code == 200
    assert res.json() == {"questionRef": seeded.typed_ref, "flagged": True}
    run = client.get(f"{_base(seeded)}/run").json()
    assert [q["flagged"] for q in run["questions"] if q["questionRef"] == seeded.typed_ref] == [
        True
    ]


def test_summary_before_marking_has_no_scores(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _wire(client, pg_sessionmaker, seeded.student_id)
    client.get(f"{_base(seeded)}/run")
    body = client.get(f"{_base(seeded)}/summary").json()
    assert body["marked"] is False
    assert body["awardedMarks"] is None and body["marksBack"] is None
    assert set(body["today"]) == {"practice", "flashcards", "paper"}
    assert body["questionCount"] == 2


_KEY_FIELDS = frozenset({"points", "correctOption", "feedback"})


def _key_paths(node: object, path: str = "$") -> list[tuple[str, object]]:
    """Every (json path, value) where an answer-key-shaped field appears, at any depth."""
    found: list[tuple[str, object]] = []
    if isinstance(node, dict):
        for name, value in node.items():
            here = f"{path}.{name}"
            if name in _KEY_FIELDS:
                found.append((here, value))
            found.extend(_key_paths(value, here))
    elif isinstance(node, list):
        for index, item in enumerate(node):
            found.extend(_key_paths(item, f"{path}[{index}]"))
    return found


def _loaded_key_paths(node: object) -> list[str]:
    """Paths of answer-key fields that carry content (not null, not an empty list)."""
    return [path for path, value in _key_paths(node) if value not in (None, [], "")]


def test_key_walker_goes_red_on_a_payload_that_leaks() -> None:
    leaky = {"questions": [{"questionRef": "q1", "correctOption": "A", "check": None}]}
    assert _loaded_key_paths(leaky) == ["$.questions[0].correctOption"]
    assert _key_paths({"questions": [{"check": None}]}) == []


def _run(client: TestClient, seeded: SeededSet) -> dict[str, Any]:
    body: dict[str, Any] = client.get(f"{_base(seeded)}/run").json()
    return body


def test_the_run_carries_no_answer_key_field_anywhere(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _wire(client, pg_sessionmaker, seeded.student_id)
    run = _run(client, seeded)
    assert _key_paths(run) == []
    # Nothing of the removed per-question check, or its combo, is on the wire.
    assert not {"combo", "bestCombo", "wonMarks"} & set(run)
    assert all("check" not in q for q in run["questions"])


def test_resume_index_follows_the_saved_answers(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _wire(client, pg_sessionmaker, seeded.student_id)
    assert _run(client, seeded)["resumeIndex"] == 0
    first, second = (q["questionRef"] for q in _run(client, seeded)["questions"])
    answers = f"/api/student/quizzes/{seeded.assignment_id}/answers"
    assert client.put(f"{answers}/{first}", json={"answerText": "A"}).status_code == 200
    assert _run(client, seeded)["resumeIndex"] == 1
    assert client.put(f"{answers}/{second}", json={"answerText": "9"}).status_code == 200
    assert _run(client, seeded)["resumeIndex"] == 1


def test_summary_has_no_combo(client: TestClient, pg_sessionmaker: sessionmaker[Session]) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _wire(client, pg_sessionmaker, seeded.student_id)
    assert "bestCombo" not in client.get(f"{_base(seeded)}/summary").json()
