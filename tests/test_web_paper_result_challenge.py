"""``POST /api/attempts/{a}/questions/{q}/challenge`` (lane L7) and what the teacher sees."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from lemely.db.class_repo import ClassService
from lemely.db.models import ParentChildLink
from lemely.db.models.enums import Role
from lemely.db.models.ops import ReviewQueueItem
from tests import test_web_paper_result as _routes

client = _routes.client
pg_sessionmaker = _routes.pg_sessionmaker
storage = _routes.storage
_as = _routes._as
seed_scanned_attempt = _routes.seed_scanned_attempt
qr_id = _routes.qr_id
_seed_user = _routes._seed_user
_question = _routes._question

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

    from tests.storage_fakes import FakeStorageBackend


def _setup(
    sm: sessionmaker[Session], storage: FakeStorageBackend, *, in_class: bool = True, **q: object
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, uuid.UUID]:
    """Returns (student, teacher, attempt, question)."""
    student = _seed_user(sm, Role.student)
    teacher = _seed_user(sm, Role.teacher, display_name="Ms. Hanna")
    if in_class:
        classes = ClassService(sm)
        cls = classes.create_class(teacher, "10B")
        assert cls.join_code is not None
        classes.join_by_code(student, cls.join_code)
    defaults: dict[str, object] = {
        "awarded": 1,
        "maximum": 4,
        "confidence_score": 0.95,
        "needs_review": False,
    }
    defaults.update(q)
    attempt = seed_scanned_attempt(sm, storage, student, [_question("1", **defaults)])  # type: ignore[arg-type]
    return student, teacher, attempt, qr_id(sm, attempt)


def _path(attempt: uuid.UUID, question: uuid.UUID) -> str:
    return f"/api/attempts/{attempt}/questions/{question}/challenge"


GOOD = "I wrote g/cm³ under the answer line, it is on the page."


def test_a_challenge_is_created_and_the_teacher_sees_the_reason(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], storage: FakeStorageBackend
) -> None:
    student, teacher, attempt, question = _setup(pg_sessionmaker, storage)
    _as(client, student, Role.student)
    resp = client.post(_path(attempt, question), json={"reason": GOOD, "comparedWithScheme": True})
    assert resp.status_code == 201
    body = resp.json()
    assert body["challengesUsed"] == 1
    assert body["questions"][0]["challenge"]["state"] == "open"
    assert body["questions"][0]["challengeBlock"] == "already_sent"

    with pg_sessionmaker() as session:
        item_id = session.scalars(
            sa.select(ReviewQueueItem.id).where(ReviewQueueItem.attempt_id == attempt)
        ).one()
    _as(client, teacher, Role.teacher)
    detail = client.get(f"/api/teacher/review/{item_id}")
    assert detail.status_code == 200
    assert detail.json()["reason"] == "student_challenge"
    assert detail.json()["challengeReason"] == GOOD


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        ({"reason": "x" * 39, "comparedWithScheme": True}, 422),
        ({"reason": "x" * 40, "comparedWithScheme": False}, 422),
        ({"reason": "x" * 40 + "\x00", "comparedWithScheme": True}, 422),
        ({"reason": "x" * 1001, "comparedWithScheme": True}, 422),
        ({"reason": "x" * 40, "comparedWithScheme": True}, 201),
    ],
)
def test_confident_mark_needs_forty_characters_and_the_tick(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    storage: FakeStorageBackend,
    payload: dict[str, object],
    status: int,
) -> None:
    student, _, attempt, question = _setup(pg_sessionmaker, storage)
    _as(client, student, Role.student)
    assert client.post(_path(attempt, question), json=payload).status_code == status


def test_low_confidence_mark_needs_twenty_and_no_tick(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], storage: FakeStorageBackend
) -> None:
    student, _, attempt, question = _setup(pg_sessionmaker, storage, confidence_score=0.55)
    # Below the review threshold the seed opens a marker review row, which would make the
    # question pending_teacher; clear it so the 20-character rule is what is under test.
    with pg_sessionmaker.begin() as session:
        session.execute(sa.delete(ReviewQueueItem).where(ReviewQueueItem.attempt_id == attempt))
    _as(client, student, Role.student)
    assert client.post(_path(attempt, question), json={"reason": "x" * 19}).status_code == 422
    assert client.post(_path(attempt, question), json={"reason": "x" * 20}).status_code == 201


def test_refusals_are_409_with_a_code(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], storage: FakeStorageBackend
) -> None:
    student, _, attempt, question = _setup(pg_sessionmaker, storage)
    _as(client, student, Role.student)
    payload = {"reason": GOOD, "comparedWithScheme": True}
    assert client.post(_path(attempt, question), json=payload).status_code == 201
    again = client.post(_path(attempt, question), json=payload)
    assert again.status_code == 409
    assert again.json()["detail"] == {
        "code": "already_sent",
        "message": "You already challenged this mark.",
    }


def test_no_class_is_no_reviewer(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], storage: FakeStorageBackend
) -> None:
    student, _, attempt, question = _setup(pg_sessionmaker, storage, in_class=False)
    _as(client, student, Role.student)
    resp = client.post(_path(attempt, question), json={"reason": GOOD, "comparedWithScheme": True})
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "no_reviewer"


def test_who_may_challenge(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], storage: FakeStorageBackend
) -> None:
    student, teacher, attempt, question = _setup(pg_sessionmaker, storage)
    parent = _seed_user(pg_sessionmaker, Role.parent)
    other = _seed_user(pg_sessionmaker, Role.student)
    with pg_sessionmaker.begin() as session:
        session.add(ParentChildLink(parent_id=parent, child_id=student))
    payload = {"reason": GOOD, "comparedWithScheme": True}
    for caller, role, status in [
        (parent, Role.parent, 403),
        (teacher, Role.teacher, 403),
        (other, Role.student, 404),
    ]:
        _as(client, caller, role)
        assert client.post(_path(attempt, question), json=payload).status_code == status
    _as(client, student, Role.student)
    assert (
        client.post(
            f"/api/attempts/not-a-uuid/questions/{question}/challenge", json=payload
        ).status_code
        == 404
    )
