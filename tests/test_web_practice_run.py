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
    overrides[get_check_launcher] = lambda: lambda svc, job: svc.perform_check(job)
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
    # The first Check can also open the submission.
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


def _question(run: dict[str, Any], ref: str) -> dict[str, Any]:
    return next(q for q in run["questions"] if q["questionRef"] == ref)


def test_unchecked_run_carries_no_answer_key_field_anywhere(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _wire(client, pg_sessionmaker, seeded.student_id)
    run = _run(client, seeded)
    assert all(q["check"] is None for q in run["questions"])
    assert _key_paths(run) == []


def test_checking_question_carries_no_key_content(
    client: TestClient, pg_sessionmaker: sessionmaker[Session]
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    _wire(client, pg_sessionmaker, seeded.student_id)
    client.app.dependency_overrides[get_check_launcher] = lambda: lambda _svc, _sid: None  # type: ignore[union-attr]
    _run(client, seeded)
    res = client.post(
        f"{_base(seeded)}/questions/{seeded.typed_ref}/check", json={"answerText": "9.22"}
    )
    assert res.status_code == 202
    run = _run(client, seeded)
    assert _question(run, seeded.typed_ref)["check"]["status"] == "checking"
    assert _loaded_key_paths(run) == []


def test_failed_question_carries_no_key_content(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)

    def _boom(**_kw: Any) -> Any:
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(practice_run_repo, "correct_paper", _boom)
    _wire(client, pg_sessionmaker, seeded.student_id)
    _run(client, seeded)
    client.post(f"{_base(seeded)}/questions/{seeded.typed_ref}/check", json={"answerText": "9.22"})
    run = _run(client, seeded)
    check = _question(run, seeded.typed_ref)["check"]
    assert check["status"] == "failed" and check["error"] == "check_failed"
    assert _loaded_key_paths(run) == []


def test_checked_questions_carry_key_content_only_inside_check(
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

    _wire(client, pg_sessionmaker, seeded.student_id)
    _run(client, seeded)
    # The MCQ is marked deterministically, before the typed-marker stub is installed.
    client.post(f"{_base(seeded)}/questions/{seeded.mcq_ref}/check", json={"answerText": "A"})
    monkeypatch.setattr(practice_run_repo, "correct_paper", _fake)
    client.post(f"{_base(seeded)}/questions/{seeded.typed_ref}/check", json={"answerText": "9.22"})
    run = _run(client, seeded)
    for ref in (seeded.mcq_ref, seeded.typed_ref):
        assert _question(run, ref)["check"]["status"] == "checked"
    loaded = _loaded_key_paths(run)
    assert any(path.endswith(".check.correctOption") for path in loaded)
    assert any(path.endswith(".check.points") for path in loaded)
    assert all(".check." in path for path in loaded), loaded
    # Nothing key-shaped sits on a question or the run itself.
    for q in run["questions"]:
        assert not _KEY_FIELDS & set(q)
    assert not _KEY_FIELDS & set(run)


def test_the_fourth_failing_check_is_429_check_limit_reached(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    seeded = seed_practice_set(pg_sessionmaker)
    calls: list[int] = []

    def _boom(**_kw: Any) -> Any:
        calls.append(1)
        raise RuntimeError("model unavailable")

    monkeypatch.setattr(practice_run_repo, "correct_paper", _boom)
    _wire(client, pg_sessionmaker, seeded.student_id)
    url = f"{_base(seeded)}/questions/{seeded.typed_ref}/check"
    for _ in range(3):
        assert client.post(url, json={"answerText": "9.22"}).status_code == 200
    res = client.post(url, json={"answerText": "discarded"})
    assert res.status_code == 429
    assert res.json()["detail"] == "check_limit_reached"
    assert len(calls) == 3
    assert _question(_run(client, seeded), seeded.typed_ref)["answerText"] == "9.22"
