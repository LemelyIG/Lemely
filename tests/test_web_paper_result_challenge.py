"""``POST /api/attempts/{a}/questions/{q}/challenge`` (lane L7) and what the teacher sees."""

from __future__ import annotations

import threading
import time
import uuid
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa

from lemely.db import paper_result_repo
from lemely.db.class_repo import ClassService
from lemely.db.models import ParentChildLink
from lemely.db.models.challenges import MarkChallenge
from lemely.db.models.enums import ReviewReason, Role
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
    # Deliberate: below REVIEW_CONFIDENCE_THRESHOLD (0.90) the seed opens a marker review
    # row, which makes the question pending_teacher. Remove it so the 20-character rule is
    # what is under test; the companion test below keeps the row and expects pending_teacher.
    with pg_sessionmaker.begin() as session:
        session.execute(sa.delete(ReviewQueueItem).where(ReviewQueueItem.attempt_id == attempt))
    _as(client, student, Role.student)
    assert client.post(_path(attempt, question), json={"reason": "x" * 19}).status_code == 422
    assert client.post(_path(attempt, question), json={"reason": "x" * 20}).status_code == 201


def test_low_confidence_mark_with_its_marker_row_is_pending_teacher(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], storage: FakeStorageBackend
) -> None:
    student, _, attempt, question = _setup(pg_sessionmaker, storage, confidence_score=0.55)
    _as(client, student, Role.student)
    resp = client.post(_path(attempt, question), json={"reason": "x" * 20})
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "pending_teacher"


def _setup_paper(
    sm: sessionmaker[Session], storage: FakeStorageBackend, count: int
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID, list[uuid.UUID]]:
    """A joined student with ``count`` confident lossy questions."""
    student = _seed_user(sm, Role.student)
    teacher = _seed_user(sm, Role.teacher)
    classes = ClassService(sm)
    cls = classes.create_class(teacher, "10B")
    assert cls.join_code is not None
    classes.join_by_code(student, cls.join_code)
    names = [str(i + 1) for i in range(count)]
    questions = [
        _question(n, awarded=1, maximum=4, confidence_score=0.95, needs_review=False) for n in names
    ]
    attempt = seed_scanned_attempt(sm, storage, student, questions)
    return student, teacher, attempt, [qr_id(sm, attempt, n) for n in names]


def test_the_fourth_challenge_on_a_paper_is_refused_with_limit(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], storage: FakeStorageBackend
) -> None:
    student, _, attempt, questions = _setup_paper(pg_sessionmaker, storage, 4)
    _as(client, student, Role.student)
    payload = {"reason": GOOD, "comparedWithScheme": True}
    for question in questions[:3]:
        assert client.post(_path(attempt, question), json=payload).status_code == 201
    fourth = client.post(_path(attempt, questions[3]), json=payload)
    assert fourth.status_code == 409
    assert fourth.json()["detail"] == {
        "code": "limit",
        "message": "You have used all 3 challenges on this paper.",
    }


def test_a_teacher_outside_the_class_never_sees_the_challenge_reason(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], storage: FakeStorageBackend
) -> None:
    student, teacher, attempt, questions = _setup_paper(pg_sessionmaker, storage, 2)
    stranger = _seed_user(pg_sessionmaker, Role.teacher)
    ClassService(pg_sessionmaker).create_class(stranger, "Other class")
    _as(client, student, Role.student)
    assert (
        client.post(
            _path(attempt, questions[0]), json={"reason": GOOD, "comparedWithScheme": True}
        ).status_code
        == 201
    )
    with pg_sessionmaker() as session:
        item_id = session.scalars(
            sa.select(ReviewQueueItem.id).where(ReviewQueueItem.attempt_id == attempt)
        ).one()

    _as(client, stranger, Role.teacher)
    denied = client.get(f"/api/teacher/review/{item_id}")
    assert denied.status_code in (403, 404)
    assert GOOD not in denied.text
    assert "challengeReason" not in denied.json()

    # A non-challenge item (a manual flag on the other question) carries no reason.
    with pg_sessionmaker.begin() as session:
        plain = ReviewQueueItem(
            attempt_id=attempt, question_result_id=questions[1], reason=ReviewReason.manual
        )
        session.add(plain)
        session.flush()
        plain_id = plain.id
    _as(client, teacher, Role.teacher)
    detail = client.get(f"/api/teacher/review/{plain_id}")
    assert detail.status_code == 200
    assert detail.json()["challengeReason"] is None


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


def _a_backend_waits_on_a_lock(sm: sessionmaker[Session]) -> bool:
    """Whether another connection to this test database is blocked waiting for a lock."""
    with sm.kw["bind"].connect() as conn:
        waiting = conn.execute(
            sa.text(
                "SELECT count(*) FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid "
                "WHERE NOT l.granted AND a.datname = current_database()"
            )
        ).scalar_one()
    return bool(waiting)


def test_two_concurrent_sends_on_one_question_make_one_challenge_and_one_already_sent(
    monkeypatch: pytest.MonkeyPatch,
    pg_sessionmaker: sessionmaker[Session],
    storage: FakeStorageBackend,
) -> None:
    """Two sends race through separate sessions, as a double tap on two tabs would.

    The attempt row is locked ``FOR UPDATE`` before the one-per-question check, so the
    second send waits for the first to commit, then sees its challenge and is refused
    ``already_sent``. The first send to reach the check holds there until the other
    send is either blocked on a lock (the lock is doing its job) or has reached the
    check too (no lock: both pass, and the unique constraint turns the loser into an
    IntegrityError, not a refusal).
    """
    student, _, attempt, question = _setup(pg_sessionmaker, storage)
    service = paper_result_repo.PaperResultService(pg_sessionmaker)

    real_block = paper_result_repo.challenge_block
    reached: list[str] = []
    reached_lock = threading.Lock()
    other_waited_on_lock = threading.Event()

    def gated_block(q: object, view: object) -> object:
        code = real_block(q, view)  # type: ignore[arg-type]
        with reached_lock:
            reached.append(threading.current_thread().name)
            first = len(reached) == 1
        if first:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and len(reached) < 2:
                if _a_backend_waits_on_a_lock(pg_sessionmaker):
                    other_waited_on_lock.set()
                    break
                time.sleep(0.02)
        return code

    monkeypatch.setattr(paper_result_repo, "challenge_block", gated_block)

    start = threading.Barrier(2, timeout=10)
    outcomes: dict[str, str] = {}

    def send(name: str) -> None:
        start.wait()
        try:
            service.send_challenge(
                student, attempt, question, reason=GOOD, compared_with_scheme=True
            )
            outcomes[name] = "sent"
        except paper_result_repo.ChallengeRefusedError as refused:
            outcomes[name] = refused.code
        except Exception as other:
            outcomes[name] = type(other).__name__

    threads = [threading.Thread(target=send, args=(n,), name=n) for n in ("first", "second")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not any(t.is_alive() for t in threads), "a send never finished"

    assert sorted(outcomes.values()) == ["already_sent", "sent"], outcomes
    assert other_waited_on_lock.is_set(), "the second send reached the check instead of waiting"
    with pg_sessionmaker() as session:
        challenges = session.scalar(
            sa.select(sa.func.count())
            .select_from(MarkChallenge)
            .where(MarkChallenge.question_result_id == question)
        )
        queued = session.scalar(
            sa.select(sa.func.count())
            .select_from(ReviewQueueItem)
            .where(
                ReviewQueueItem.question_result_id == question,
                ReviewQueueItem.reason == ReviewReason.student_challenge,
            )
        )
    assert (challenges, queued) == (1, 1)
