"""``/api/attempts/...`` (lane L7): the result read and the crop, as an authz matrix.

Callers: the owner, another student, a linked parent, an unlinked parent, the
student's teacher, a school admin, a platform admin, and nobody. Targets: the
owner's attempt, a soft-deleted attempt, another student's attempt, a question id
from another attempt, an unknown id and a malformed id. Every cell is asserted.
All scans are synthetic (``tests/test_web_review.py``'s generator).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
import structlog
from fastapi.testclient import TestClient

from lemely.core.analytics import predict_grade
from lemely.core.schemas import (
    AccuracyReport,
    BoundarySourceTag,
    CorrectionResult,
    ExamMetadata,
    SourceBox,
    WeaknessReport,
)
from lemely.db.attempt_repo import AttemptRepository
from lemely.db.class_repo import ClassService
from lemely.db.models import ParentChildLink
from lemely.db.models.attempts import Attempt, QuestionResult, Upload
from lemely.db.models.enums import Role
from lemely.db.paper_result_repo import PaperResultService
from lemely.db.review_repo import ReviewService
from lemely.io.scan_limits import ScanRejectedError
from lemely.runtime import sandbox
from lemely.web import create_app
from lemely.web.deps import (
    AuthContext,
    get_auth_context,
    get_paper_result_service,
    get_review_service,
    get_settings,
    get_storage_backend,
)
from tests import test_web_review as _review
from tests.conftest import _scheme
from tests.sandbox_fixtures import in_process_sandbox, sandboxed  # noqa: F401
from tests.storage_fakes import FakeStorageBackend

pg_sessionmaker = _review.pg_sessionmaker
_seed_user = _review._seed_user
_question = _review._question
_report = _review._report
_synthetic_scan = _review._synthetic_scan
_MARK_BOX = _review._MARK_BOX
_MARKED_PAGE = _review._MARKED_PAGE

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

NOT_FOUND = {"detail": "No such paper"}
CHILD_NOT_FOUND = {"detail": {"code": "child_not_found", "message": "Child not found."}}
CROP_ABSENT = {"detail": "No scan crop for this answer"}


@pytest.fixture
def storage() -> FakeStorageBackend:
    return FakeStorageBackend()


@pytest.fixture
def client(
    pg_sessionmaker: sessionmaker[Session], storage: FakeStorageBackend
) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_paper_result_service] = lambda: PaperResultService(pg_sessionmaker)
    app.dependency_overrides[get_review_service] = lambda: ReviewService(
        pg_sessionmaker, ClassService(pg_sessionmaker)
    )
    app.dependency_overrides[get_storage_backend] = lambda: storage
    yield TestClient(app)
    app.dependency_overrides.clear()


def _as(client: TestClient, user: uuid.UUID, role: Role) -> None:
    client.app.dependency_overrides[get_auth_context] = lambda: AuthContext(  # type: ignore[union-attr]
        user_id=str(user), role=role.value
    )


def seed_scanned_attempt(
    sm: sessionmaker[Session],
    storage: FakeStorageBackend,
    owner: uuid.UUID,
    questions: list,  # list[CorrectedQuestion]
    *,
    with_box: bool = True,
    store_object: bool = True,
    with_scheme: bool = False,
) -> uuid.UUID:
    """An attempt with an uploaded synthetic scan and (optionally) a box per question."""
    upload_id = uuid.uuid4()
    object_path = f"students/{owner}/{upload_id.hex}/scan.pdf"
    scan = _synthetic_scan()
    with sm.begin() as session:
        session.add(
            Upload(
                id=upload_id,
                user_id=owner,
                storage_path=object_path,
                original_filename="scan.pdf",
                content_type="application/pdf",
                byte_size=len(scan),
            )
        )
    if store_object:
        storage.upload(get_settings().storage.bucket, object_path, scan, "application/pdf")
    if with_box:
        for question in questions:
            question.source_box = SourceBox(page=_MARKED_PAGE, box=list(_MARK_BOX))
    return AttemptRepository(sm).persist_correction(
        user_id=str(owner),
        report=_report(questions),
        upload_id=upload_id,
        mark_scheme=_scheme() if with_scheme else None,
    )


def qr_id(sm: sessionmaker[Session], attempt: uuid.UUID, question_id: str = "1") -> uuid.UUID:
    with sm() as session:
        return session.scalars(
            sa.select(QuestionResult.id).where(
                QuestionResult.attempt_id == attempt, QuestionResult.question_id == question_id
            )
        ).one()


@dataclass(frozen=True)
class World:
    users: dict[str, uuid.UUID]
    attempt: uuid.UUID
    qr: uuid.UUID
    deleted_attempt: uuid.UUID
    deleted_qr: uuid.UUID
    other_attempt: uuid.UUID
    other_qr: uuid.UUID


ROLES = {
    "owner": Role.student,
    "other_student": Role.student,
    "linked_parent": Role.parent,
    "other_parent": Role.parent,
    "teacher": Role.teacher,
    "school_admin": Role.school_admin,
    "platform_admin": Role.platform_admin,
}


@pytest.fixture
def world(pg_sessionmaker: sessionmaker[Session], storage: FakeStorageBackend) -> World:
    users = {name: _seed_user(pg_sessionmaker, role) for name, role in ROLES.items()}
    classes = ClassService(pg_sessionmaker)
    cls = classes.create_class(users["teacher"], "10B")
    assert cls.join_code is not None
    classes.join_by_code(users["owner"], cls.join_code)
    with pg_sessionmaker.begin() as session:
        session.add(ParentChildLink(parent_id=users["linked_parent"], child_id=users["owner"]))
        session.add(
            ParentChildLink(parent_id=users["other_parent"], child_id=users["other_student"])
        )
    q = lambda: _question("1", awarded=1, maximum=4, confidence_score=0.95, needs_review=False)  # noqa: E731
    attempt = seed_scanned_attempt(pg_sessionmaker, storage, users["owner"], [q()])
    deleted = seed_scanned_attempt(pg_sessionmaker, storage, users["owner"], [q()])
    other = seed_scanned_attempt(pg_sessionmaker, storage, users["other_student"], [q()])
    with pg_sessionmaker.begin() as session:
        session.get(Attempt, deleted).deleted_at = datetime.now(UTC)  # type: ignore[union-attr]
    return World(
        users=users,
        attempt=attempt,
        qr=qr_id(pg_sessionmaker, attempt),
        deleted_attempt=deleted,
        deleted_qr=qr_id(pg_sessionmaker, deleted),
        other_attempt=other,
        other_qr=qr_id(pg_sessionmaker, other),
    )


def _target(world: World, name: str) -> tuple[str, str]:
    return {
        "own": (str(world.attempt), str(world.qr)),
        "deleted": (str(world.deleted_attempt), str(world.deleted_qr)),
        "other": (str(world.other_attempt), str(world.other_qr)),
        "mismatch": (str(world.attempt), str(world.other_qr)),
        "unknown": (str(uuid.uuid4()), str(uuid.uuid4())),
        "malformed": ("not-a-uuid", "nope"),
    }[name]


MATRIX = [
    ("owner", "own", 200),
    ("linked_parent", "own", 200),
    ("other_student", "own", 404),
    ("other_parent", "own", 404),
    ("teacher", "own", 403),
    ("school_admin", "own", 403),
    ("platform_admin", "own", 403),
    ("owner", "deleted", 404),
    ("linked_parent", "deleted", 404),
    ("owner", "other", 404),
    ("linked_parent", "other", 404),
    ("owner", "mismatch", 404),
    ("owner", "unknown", 404),
    ("owner", "malformed", 404),
    ("linked_parent", "malformed", 404),
]


def _not_found_for(caller: str) -> dict[str, object]:
    """A parent reads the uniform child_not_found 404; every other caller, the paper one."""
    return CHILD_NOT_FOUND if ROLES[caller] == Role.parent else NOT_FOUND


@pytest.mark.usefixtures("in_process_sandbox")
@pytest.mark.parametrize(("caller", "target", "status"), MATRIX)
def test_crop_matrix(
    client: TestClient, world: World, caller: str, target: str, status: int
) -> None:
    _as(client, world.users[caller], ROLES[caller])
    attempt, question = _target(world, target)
    resp = client.get(f"/api/attempts/{attempt}/questions/{question}/crop")
    assert resp.status_code == status
    if status == 200:
        assert resp.headers["content-type"] == "image/png"
        assert resp.headers["cache-control"] == "private, no-store"
    if status == 404:
        assert resp.json() == _not_found_for(caller)


@pytest.mark.parametrize(("caller", "target", "status"), [m for m in MATRIX if m[1] != "mismatch"])
def test_result_matrix(
    client: TestClient, world: World, caller: str, target: str, status: int
) -> None:
    _as(client, world.users[caller], ROLES[caller])
    attempt, _ = _target(world, target)
    resp = client.get(f"/api/attempts/{attempt}/result")
    assert resp.status_code == status
    if status == 404:
        assert resp.json() == _not_found_for(caller)


@pytest.mark.parametrize(
    ("caller", "target"),
    [
        ("linked_parent", "own"),
        ("other_parent", "own"),
        ("linked_parent", "deleted"),
        ("linked_parent", "other"),
        ("linked_parent", "malformed"),
    ],
)
def test_a_parent_result_is_never_stored_by_a_cache(
    client: TestClient, world: World, caller: str, target: str
) -> None:
    """A child's result is private to the linked parent on every status, the 404 too."""
    _as(client, world.users[caller], ROLES[caller])
    attempt, _ = _target(world, target)
    resp = client.get(f"/api/attempts/{attempt}/result")
    assert resp.headers["cache-control"] == "private, no-store"


def test_only_a_parent_result_200_carries_no_store(client: TestClient, world: World) -> None:
    """The student's own 200 is left cacheable; the linked parent's is not."""
    url = f"/api/attempts/{world.attempt}/result"
    _as(client, world.users["owner"], ROLES["owner"])
    student = client.get(url)
    _as(client, world.users["linked_parent"], ROLES["linked_parent"])
    parent = client.get(url)
    assert (student.status_code, parent.status_code) == (200, 200)
    assert "no-store" not in student.headers.get("cache-control", "")
    assert parent.headers["cache-control"] == "private, no-store"


def test_unauthenticated_is_401_on_both_reads(client: TestClient, world: World) -> None:
    client.app.dependency_overrides.pop(get_auth_context, None)  # type: ignore[union-attr]
    assert client.get(f"/api/attempts/{world.attempt}/result").status_code == 401
    assert client.get(f"/api/attempts/{world.attempt}/questions/{world.qr}/crop").status_code == 401


CHALLENGE_URL = "/api/attempts/{attempt}/questions/{qr}/challenge"
CHALLENGE_BODY = {"reason": "x" * 50, "comparedWithScheme": True}


@pytest.mark.parametrize(
    ("caller", "role", "status"),
    [
        ("linked_parent", Role.parent, 403),
        ("teacher", Role.teacher, 403),
        ("school_admin", Role.school_admin, 403),
        ("platform_admin", Role.platform_admin, 403),
        (None, None, 401),
    ],
)
def test_challenge_is_student_only(
    client: TestClient, world: World, caller: str | None, role: Role | None, status: int
) -> None:
    if caller is None or role is None:
        client.app.dependency_overrides.pop(get_auth_context, None)  # type: ignore[union-attr]
    else:
        _as(client, world.users[caller], role)
    url = CHALLENGE_URL.format(attempt=world.attempt, qr=world.qr)
    assert client.post(url, json=CHALLENGE_BODY).status_code == status


@pytest.mark.parametrize("target", ["deleted", "other", "mismatch", "unknown", "malformed"])
def test_challenge_denials_are_non_enumerating(
    client: TestClient, world: World, target: str
) -> None:
    _as(client, world.users["owner"], Role.student)
    attempt, question = _target(world, target)
    resp = client.post(
        f"/api/attempts/{attempt}/questions/{question}/challenge",
        json={"reason": "x" * 50, "comparedWithScheme": True},
    )
    assert resp.status_code == 404
    assert resp.json() == NOT_FOUND


def test_other_student_cannot_challenge(client: TestClient, world: World) -> None:
    _as(client, world.users["other_student"], Role.student)
    resp = client.post(
        f"/api/attempts/{world.attempt}/questions/{world.qr}/challenge",
        json={"reason": "x" * 50, "comparedWithScheme": True},
    )
    assert resp.status_code == 404
    assert resp.json() == NOT_FOUND


def test_challenge_happy_path_409_and_422(client: TestClient, world: World) -> None:
    _as(client, world.users["owner"], Role.student)
    url = f"/api/attempts/{world.attempt}/questions/{world.qr}/challenge"
    short = client.post(url, json={"reason": "too short", "comparedWithScheme": True})
    assert short.status_code == 422
    assert isinstance(short.json()["detail"], str)
    ok = client.post(url, json={"reason": "x" * 50, "comparedWithScheme": True})
    assert ok.status_code == 201, ok.text
    assert ok.json()["challengesUsed"] == 1
    again = client.post(url, json={"reason": "x" * 50, "comparedWithScheme": True})
    assert again.status_code == 409
    assert again.json()["detail"]["code"] == "already_sent"
    assert isinstance(again.json()["detail"]["message"], str)


@pytest.mark.usefixtures("in_process_sandbox")
def test_crop_absences_share_one_body(
    client: TestClient, pg_sessionmaker: sessionmaker[Session], storage: FakeStorageBackend
) -> None:
    owner = _seed_user(pg_sessionmaker, Role.student)
    q = lambda: _question("1", awarded=1, maximum=4, confidence_score=0.95, needs_review=False)  # noqa: E731
    no_box = seed_scanned_attempt(pg_sessionmaker, storage, owner, [q()], with_box=False)
    expired = seed_scanned_attempt(pg_sessionmaker, storage, owner, [q()], store_object=False)
    _as(client, owner, Role.student)
    first = client.get(f"/api/attempts/{no_box}/questions/{qr_id(pg_sessionmaker, no_box)}/crop")
    second = client.get(f"/api/attempts/{expired}/questions/{qr_id(pg_sessionmaker, expired)}/crop")
    assert first.status_code == 404 and first.json() == NOT_FOUND  # no box: visibility-shaped
    assert second.status_code == 404 and second.json() == CROP_ABSENT  # stored object gone


@pytest.mark.usefixtures("in_process_sandbox")
@pytest.mark.parametrize("caller", ["owner", "linked_parent"])
def test_soft_deleted_upload_denies_the_crop(
    client: TestClient, world: World, pg_sessionmaker: sessionmaker[Session], caller: str
) -> None:
    """A live attempt whose Upload row was soft-deleted must not serve its scan."""
    with pg_sessionmaker.begin() as session:
        upload_id = session.scalars(
            sa.select(Attempt.upload_id).where(Attempt.id == world.attempt)
        ).one()
        session.execute(
            sa.update(Upload)
            .where(Upload.id == upload_id)
            .values(deleted_at=datetime.now(UTC))
            .execution_options(include_deleted=True)
        )
    _as(client, world.users[caller], ROLES[caller])
    resp = client.get(f"/api/attempts/{world.attempt}/questions/{world.qr}/crop")
    assert resp.status_code == 404
    assert resp.json() == _not_found_for(caller)


@pytest.mark.usefixtures("sandboxed")
def test_crop_is_503_when_no_worker_can_start(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox.INTERACTIVE_WORKER, "_spawn", lambda: False)
    _as(client, world.users["owner"], Role.student)
    with structlog.testing.capture_logs() as logs:
        resp = client.get(f"/api/attempts/{world.attempt}/questions/{world.qr}/crop")
    assert resp.status_code == 503, resp.text
    assert (
        resp.json()["detail"] == "Scan rendering is temporarily unavailable. Try again in a moment."
    )
    (failed,) = [e for e in logs if e["event"] == "answer_crop_render_failed"]
    assert failed["reason"] == "unavailable"
    assert failed["attempt_id"] == str(world.attempt)


@pytest.mark.usefixtures("in_process_sandbox")
def test_crop_scan_rejected_is_422_with_its_message(
    client: TestClient, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> bytes:
        raise ScanRejectedError("This scan is too large to show.", reason="crop_page_cap")

    monkeypatch.setattr(sandbox.INTERACTIVE_WORKER, "call", refuse)
    _as(client, world.users["owner"], Role.student)
    with structlog.testing.capture_logs() as logs:
        resp = client.get(f"/api/attempts/{world.attempt}/questions/{world.qr}/crop")
    assert resp.status_code == 422
    assert resp.json() == {"detail": "This scan is too large to show."}
    (event,) = [e for e in logs if e["event"] == "answer_crop_scan_rejected"]
    assert event["reason"] == "crop_page_cap"


def test_student_payload_shape(client: TestClient, world: World) -> None:
    _as(client, world.users["owner"], Role.student)
    body = client.get(f"/api/attempts/{world.attempt}/result").json()
    assert body["viewer"] == "student"
    assert body["challengeLimit"] == 3
    assert body["challengesUsed"] == 0
    assert body["reviewer"]["className"] == "10B"
    question = body["questions"][0]
    assert question["lostMarks"] == 3
    assert question["hasCrop"] is True
    assert question["challengeBlock"] is None, question
    assert question["canChallenge"] is True
    assert question["confirmChallenge"] is True
    assert question["minReasonChars"] == 40
    assert question["needsSchemeTick"] is True
    # Never on a student payload: integrity, the raw reason, the per-point verdict.
    flat = str(body)
    for banned in ("plagiarism", "reviewReason", "matchedPointIds", "awardedPoints"):
        assert banned not in flat


def _marked_with(
    pg_sessionmaker: sessionmaker[Session],
    owner: uuid.UUID,
    boundaries: dict[str, float],
    source: BoundarySourceTag,
) -> uuid.UUID:
    """An attempt marked by the real grade step against ``boundaries`` of the given source."""
    correction = CorrectionResult(
        metadata=ExamMetadata(
            subject_code="9999",
            paper_number=1,
            paper_variant=1,
            session_month="May/June",
            session_year=2020,
        ),
        questions=[_question("1", awarded=3, maximum=4, confidence_score=0.95, needs_review=False)],
    )
    report = AccuracyReport(
        correction=correction,
        weaknesses=WeaknessReport(weak_areas=[]),
        grade_prediction=predict_grade(correction, boundaries=boundaries, boundary_source=source),
    )
    return AttemptRepository(pg_sessionmaker).persist_correction(user_id=str(owner), report=report)


def test_an_estimated_grade_is_shown_like_any_other_and_flagged_for_analytics(
    client: TestClient, world: World, pg_sessionmaker: sessionmaker[Session]
) -> None:
    attempt = _marked_with(
        pg_sessionmaker, world.users["owner"], {"A": 70.0, "B": 60.0}, "interpolated"
    )
    _as(client, world.users["owner"], Role.student)
    body = client.get(f"/api/attempts/{attempt}/result").json()
    assert (body["awardedMarks"], body["maxMarks"], body["percentage"]) == (3, 4, 75)
    assert body["grade"] == "A"
    assert body["boundaryEstimated"] is True
    # No sentence about the estimate travels with the result.
    assert not [
        key
        for key in body
        if "note" in key.lower() or "estimate" in key.lower().replace("boundaryestimated", "")
    ]


def test_a_paper_nothing_was_published_for_shows_its_mark_and_no_grade(
    client: TestClient, world: World, pg_sessionmaker: sessionmaker[Session]
) -> None:
    attempt = _marked_with(pg_sessionmaker, world.users["owner"], {}, "unavailable")
    _as(client, world.users["owner"], Role.student)
    response = client.get(f"/api/attempts/{attempt}/result")
    assert response.status_code == 200
    body = response.json()
    assert (body["awardedMarks"], body["maxMarks"], body["percentage"]) == (3, 4, 75)
    assert body["grade"] is None
    assert body["nextGrade"] is None
    assert body["marksToNextGrade"] is None
    assert body["boundaryEstimated"] is False


def test_a_published_series_is_not_flagged(
    client: TestClient, world: World, pg_sessionmaker: sessionmaker[Session]
) -> None:
    attempt = _marked_with(pg_sessionmaker, world.users["owner"], {"A": 70.0}, "exact")
    _as(client, world.users["owner"], Role.student)
    body = client.get(f"/api/attempts/{attempt}/result").json()
    assert body["grade"] == "A"
    assert body["boundaryEstimated"] is False


def test_parent_payload_cannot_challenge(client: TestClient, world: World) -> None:
    _as(client, world.users["linked_parent"], Role.parent)
    body = client.get(f"/api/attempts/{world.attempt}/result").json()
    assert body["viewer"] == "parent"
    assert body["reviewer"] is None
    assert body["questions"][0]["canChallenge"] is False
    assert body["questions"][0]["selfReviewable"] is False


def _scheme_text_for(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],
    storage: FakeStorageBackend,
    world: World,
    confidence: float,
) -> str | None:
    question = _question(
        "1a", awarded=1, maximum=3, confidence_score=confidence, needs_review=False
    )
    attempt = seed_scanned_attempt(
        pg_sessionmaker, storage, world.users["owner"], [question], with_scheme=True
    )
    _as(client, world.users["owner"], Role.student)
    body = client.get(f"/api/attempts/{attempt}/result").json()
    return body["questions"][0]["schemeText"]


def test_scheme_text_is_none_on_a_confident_loss(
    client: TestClient,
    world: World,
    pg_sessionmaker: sessionmaker[Session],
    storage: FakeStorageBackend,
) -> None:
    assert _scheme_text_for(client, pg_sessionmaker, storage, world, 0.90) is None


def test_scheme_text_is_populated_on_a_low_confidence_loss(
    client: TestClient,
    world: World,
    pg_sessionmaker: sessionmaker[Session],
    storage: FakeStorageBackend,
) -> None:
    text = _scheme_text_for(client, pg_sessionmaker, storage, world, 0.50)
    assert text == "Correct method; Answer to 3sf; Units stated"


def test_s1_percentage_rounds_half_up_not_to_even() -> None:
    """62.5 shows as 63 (as the JS ``Math.round`` screens do), not Python's banker's 62."""
    from lemely.web.routers.paper_result import _percent

    assert _percent(62.5) == 63
