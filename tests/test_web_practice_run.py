"""Route tests for the L3 practice-run endpoints (/api/student/practice/{id}/...)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from lemely.db import practice_run_repo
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
from lemely.web.routers.practice_run import get_check_launcher
from tests import practice_run_fixtures as _fixtures
from tests.practice_run_fixtures import fake_correction, seed_practice_set, seed_user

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
    service = PracticeRunService(sm, gemini_client=None)
    overrides = client.app.dependency_overrides  # type: ignore[union-attr]
    overrides[get_practice_run_service] = lambda: service
    overrides[get_quiz_taking_service] = lambda: QuizTakingService(sm, ClassService(sm))
    overrides[get_xp_service] = lambda: XpService(sm)
    overrides[get_check_launcher] = lambda: lambda svc, state_id: svc.perform_check(state_id)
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
        assert q["check"] is None
        assert not {"mcqAnswer", "markSchemePoints", "modelAnswer"} & set(q)
    assert body["resumeIndex"] == 0


def test_other_students_and_unknown_ids_are_refused_without_data(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    stranger = seed_user(pg_sessionmaker)
    _wire(client, pg_sessionmaker, stranger)
    for method, path in [
        ("get", "/run"),
        ("get", f"/questions/{seeded.mcq_ref}/check"),
        ("get", "/summary"),
    ]:
        res = getattr(client, method)(f"{_base(seeded)}{path}")
        assert res.status_code == 403, path
        assert "questions" not in res.json()
    res = client.post(f"{_base(seeded)}/questions/{seeded.mcq_ref}/check", json={"answerText": "A"})
    assert res.status_code == 403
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


def test_mcq_check_is_instant_and_locks_the_answer(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _wire(client, pg_sessionmaker, seeded.student_id)
    client.get(f"{_base(seeded)}/run")
    res = client.post(f"{_base(seeded)}/questions/{seeded.mcq_ref}/check", json={"answerText": "A"})
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "checked"
    assert (body["awardedMarks"], body["maximumMarks"]) == (1, 1)
    assert body["correctOption"] == "A"
    assert body["combo"] == 1 and body["wonMarks"] == 1
    # The quiz autosave now refuses this question.
    locked = client.put(
        f"/api/student/quizzes/{seeded.assignment_id}/answers/{seeded.mcq_ref}",
        json={"answerText": "B"},
    )
    assert locked.status_code == 422
    # Repeating the check returns the stored result, unchanged.
    again = client.post(
        f"{_base(seeded)}/questions/{seeded.mcq_ref}/check", json={"answerText": "B"}
    )
    assert again.status_code == 200 and again.json()["awardedMarks"] == 1


def test_typed_check_is_accepted_then_readable(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)

    def _fake(**_kw: Any) -> Any:
        return fake_correction(
            seeded.typed_ref,
            2,
            3,
            verdicts=[("p1", "awarded"), ("p2", "awarded"), ("p3", "withheld")],
        )

    monkeypatch.setattr(practice_run_repo, "correct_paper", _fake)
    _wire(client, pg_sessionmaker, seeded.student_id)
    client.get(f"{_base(seeded)}/run")
    res = client.post(
        f"{_base(seeded)}/questions/{seeded.typed_ref}/check",
        json={"answerText": "9.22", "workingText": "2a = (6, 8)"},
    )
    assert res.status_code in {200, 202}
    got = client.get(f"{_base(seeded)}/questions/{seeded.typed_ref}/check")
    assert got.status_code == 200
    body = got.json()
    assert body["status"] == "checked"
    assert [p["verdict"] for p in body["points"]] == ["awarded", "awarded", "withheld"]
    assert body["error"] is None


def test_unchecked_question_is_404_and_empty_answer_is_422(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _wire(client, pg_sessionmaker, seeded.student_id)
    client.get(f"{_base(seeded)}/run")
    res = client.get(f"{_base(seeded)}/questions/{seeded.typed_ref}/check")
    assert res.status_code == 404 and res.json()["detail"] == "not_checked"
    res = client.post(
        f"{_base(seeded)}/questions/{seeded.typed_ref}/check", json={"answerText": " "}
    )
    assert res.status_code == 422 and res.json()["detail"] == "empty_answer"
    res = client.post(f"{_base(seeded)}/questions/q99/check", json={"answerText": "x"})
    assert res.status_code == 422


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


def test_answer_key_appears_only_inside_check_of_a_checked_question(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    """Leak guard: correctOption and scheme points only after the answer is locked."""
    seeded = seed_practice_set(pg_sessionmaker)
    _wire(client, pg_sessionmaker, seeded.student_id)
    before = client.get(f"{_base(seeded)}/run").json()
    for q in before["questions"]:
        assert q["check"] is None
    assert "correctOption" not in str(before) and "points" not in str(before)

    client.post(f"{_base(seeded)}/questions/{seeded.mcq_ref}/check", json={"answerText": "A"})
    after = client.get(f"{_base(seeded)}/run").json()
    by_ref = {q["questionRef"]: q for q in after["questions"]}
    assert by_ref[seeded.mcq_ref]["check"]["status"] == "checked"
    assert by_ref[seeded.mcq_ref]["check"]["correctOption"] == "A"
    typed = by_ref[seeded.typed_ref]
    assert typed["check"] is None
    assert not {"correctOption", "points", "feedback", "awardedMarks"} & set(typed)
    assert not {"correctOption", "points", "feedback"} & set(after)
