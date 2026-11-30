"""T19 and T20: a tutor's students and the tutor's view of one (SPEC §b.2, §e.2, O2, O3, SC-11).

Route-level. Apps are built with ``tests.tutoring_app.app_with_routers`` through
``tests.test_tutor_grant_repo.grants_client`` (a lane never edits
``lemely/web/app.py``); ``create_app`` already serves the teacher routes, so the
parity test reads ``GET /api/teacher/students/{id}`` from the same app.

* T20's ``detail`` is the teacher route's response with acknowledgements removed,
  passed through ``project_for_tutor`` at the request's instant (SPEC §e.2: the
  route-level parity test that replaced the old one, F31). The teacher route's
  own day counts stay elapsed days: only the tutor's copy is recounted.
* T20's JSON has exactly the key paths of SPEC §b.3 ``TutorStudentDetailDTO`` and
  ``schemas_analytics.StudentDetailDTO``, written out below by hand: a field added
  to any nested DTO the route serialises through is a new key, and a red test.
* Every ended grant answers one 403 ``access_ended`` with the same body (SC-11).
* A teacher without a tutor profile gets 404 ``no_tutor_profile`` on both (O1).
* T19's ``nextCursor`` names the last grant served and nothing else: no grant
  instant, no time of day (ID-9, F30-6).
"""

from __future__ import annotations

import base64
import json
import re
import uuid
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa

from lemely.core.at_risk import assess_at_risk, flag_fingerprint
from lemely.db.at_risk_repo import AtRiskAckService
from lemely.db.class_repo import ClassService
from lemely.db.history_repo import DbHistoryStore
from lemely.db.models.enums import GrantRevokeReason, Role
from lemely.db.models.profiles import StudentSubjectEnrolment
from lemely.web.routers.tutor_students import STUDENTS_ENDPOINT
from lemely.web.schemas_analytics import StudentDetailDTO
from lemely.web.student_detail_view import project_for_tutor
from tests.test_tutor_grant_repo import (
    add_grant,
    add_student,
    audit_rows,
    grants_client,
    link_parent,
    seed_history,
)
from tests.test_tutor_review_repo import add_booking
from tests.tutoring_db import (
    NOW,
    act_as,
    add_block,
    add_subject,
    add_tutor,
    add_user,
    emptied_after,
    tutoring_database,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session, sessionmaker

NO_STORE = "private, no-store"
ACCESS_ENDED = {
    "detail": {
        "code": "access_ended",
        "message": "This student's progress is no longer shared with you.",
    }
}


@pytest.fixture(scope="module")
def tutoring_db() -> Iterator[sessionmaker[Session]]:
    with tutoring_database() as factory:
        yield factory


@pytest.fixture
def sm(tutoring_db: sessionmaker[Session]) -> Iterator[sessionmaker[Session]]:
    yield from emptied_after(tutoring_db)


@pytest.fixture
def client(sm: sessionmaker[Session]) -> Iterator[TestClient]:
    test_client = grants_client(sm)
    yield test_client
    test_client.app.dependency_overrides.clear()  # type: ignore[attr-defined]


def set_target(sm: sessionmaker[Session], student: uuid.UUID, subject: str, grade: str) -> None:
    with sm.begin() as session:
        session.add(
            StudentSubjectEnrolment(user_id=student, subject_code=subject, target_grade=grade)
        )


# ---------------------------------------------------------------------------
# The parity test (SPEC §e.2)
# ---------------------------------------------------------------------------


def _world_with_roster_and_grant(sm: sessionmaker[Session]) -> tuple[uuid.UUID, uuid.UUID]:
    """A teacher who teaches the student's class **and** holds a grant from them.

    Returns ``(teacher_user_id, student_id)``. The student has three declining
    papers, an inactivity streak and a target grade, so every at-risk rule fires.
    """
    add_subject(sm, code="0625", name="Physics")
    tutor = add_tutor(sm, subjects=["0625"])
    student = add_student(sm, display_name="Amelia")
    classes = ClassService(sm)
    made = classes.create_class(tutor.user_id, "Physics 10A")
    assert made.join_code is not None
    classes.join_by_code(student, made.join_code)
    seed_history(sm, student)
    set_target(sm, student, "0625", "A")
    add_grant(sm, student, tutor)
    return tutor.user_id, student


def test_t20_equals_projection_of_teacher_route(
    sm: sessionmaker[Session], client: TestClient
) -> None:
    teacher, student = _world_with_roster_and_grant(sm)
    # The teacher acknowledged one flag on T-05: the tutor's view must not carry it.
    history = DbHistoryStore(sm).load(str(student))
    flag = assess_at_risk(history, targets={"0625": "A"}, now=_now()).flags[0]
    AtRiskAckService(sm, ClassService(sm)).acknowledge(
        teacher, Role.teacher, student, flag.reason, flag_fingerprint(flag), note="Called home"
    )
    act_as(client, teacher, Role.teacher)

    before = _now()
    teacher_view = client.get(f"/api/teacher/students/{student}")
    tutor_view = client.get(f"/api/tutor/students/{student}")
    after = _now()

    assert teacher_view.status_code == 200, teacher_view.text
    assert tutor_view.status_code == 200, tutor_view.text
    teacher_json = teacher_view.json()
    assert any(f["acknowledged"] is not None for f in teacher_json["atRiskFlags"])  # red case
    # The teacher route still counts elapsed 24-hour days (teacher.py is untouched).
    last_active = datetime.fromisoformat(teacher_json["engagement"]["lastActiveAt"])
    elapsed = {(before - last_active).days, (after - last_active).days}
    assert teacher_json["engagement"]["daysSinceLastSubmission"] in elapsed
    for item in teacher_json["atRiskFlags"]:
        item["acknowledged"] = None
    # T20 read its own clock between ``before`` and ``after``; the projection only uses
    # that instant's day in the tutor's zone, so one of the two must match.
    expected = [
        project_for_tutor(
            StudentDetailDTO.model_validate(teacher_json), zone="Africa/Cairo", now=instant
        ).model_dump(mode="json")
        for instant in (before, after)
    ]
    assert tutor_view.json()["detail"] in expected
    # Non-vacuity: the compared detail has every part populated.
    detail = tutor_view.json()["detail"]
    assert detail["attempts"] and detail["trend"] and detail["weaknesses"] and detail["subjects"]
    assert {f["reason"] for f in detail["atRiskFlags"]} == {
        "declining_trend",
        "below_target",
        "inactive",
    }
    assert "Called home" not in tutor_view.text
    assert tutor_view.headers["cache-control"] == NO_STORE


def _now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------
# No key outside the DTO (non-vacuity: >= 1 key compared per nested DTO)
# ---------------------------------------------------------------------------


#: Every key path T20 may send, copied by hand at b8aae9c5 from SPEC §b.3
#: (``TutorStudentDetailDTO``) and ``lemely/web/schemas_analytics.py``
#: (``StudentDetailDTO`` and the DTOs nested in it), plus the at-risk ``evidence``
#: keys ``teacher._at_risk_flag_dto`` writes. ``[]`` marks a list element. Deliberately
#: not read from the DTO classes the route serialises through: a field added to any of
#: them must fail here until someone decides a tutor may see it. ``acknowledged`` is
#: always null for a tutor, so no ``AtRiskAcknowledgementDTO`` key may appear.
T20_KEY_PATHS: frozenset[str] = frozenset(
    {
        # TutorStudentDetailDTO (SPEC §b.3)
        "detail",
        "grantId",
        "grantedAt",
        "accessRecordedAt",
        # StudentDetailDTO
        "detail.studentId",
        "detail.displayName",
        "detail.subjects",
        "detail.attempts",
        "detail.weaknesses",
        "detail.trend",
        "detail.isAtRisk",
        "detail.atRiskFlags",
        "detail.engagement",
        # SubjectPredictionDTO
        "detail.subjects[].subjectCode",
        "detail.subjects[].predictedGrade",
        "detail.subjects[].latestPercentage",
        "detail.subjects[].paperCount",
        # L8 additive fields: the key exists on the shared DTO; the teacher-only values
        # (gradeLinePercent, attemptId, openReviews) are stripped by project_for_tutor and
        # asserted null/0 in tests/test_web_student_detail_redesign.py.
        "detail.subjects[].subjectName",
        "detail.subjects[].previousGrade",
        "detail.subjects[].gradeLinePercent",
        # AttemptDTO
        "detail.attempts[].paperId",
        "detail.attempts[].subjectCode",
        "detail.attempts[].paperNumber",
        "detail.attempts[].paperVariant",
        "detail.attempts[].awardedMarks",
        "detail.attempts[].maximumMarks",
        "detail.attempts[].percentage",
        "detail.attempts[].grade",
        "detail.attempts[].recordedAt",
        "detail.attempts[].attemptId",
        "detail.attempts[].sessionMonth",
        "detail.attempts[].sessionYear",
        "detail.attempts[].openReviews",
        # StudentWeaknessDTO
        "detail.weaknesses[].topic",
        "detail.weaknesses[].lostMarks",
        "detail.weaknesses[].maximumMarks",
        "detail.weaknesses[].accuracy",
        "detail.weaknesses[].questionIds",
        # StudentTrendPointDTO
        "detail.trend[].recordedAt",
        "detail.trend[].percentage",
        "detail.trend[].subjectCode",
        # AtRiskFlagDTO
        "detail.atRiskFlags[].reason",
        "detail.atRiskFlags[].summary",
        "detail.atRiskFlags[].evidence",
        "detail.atRiskFlags[].acknowledged",
        # at-risk evidence: declining_trend, below_target, inactive
        "detail.atRiskFlags[].evidence.percentages",
        "detail.atRiskFlags[].evidence.targetGrade",
        "detail.atRiskFlags[].evidence.predictedGrade",
        "detail.atRiskFlags[].evidence.positionsBelow",
        "detail.atRiskFlags[].evidence.daysInactive",
        "detail.atRiskFlags[].evidence.lastActiveAt",
        # StudentEngagementDTO
        "detail.engagement.totalPapers",
        "detail.engagement.lastActiveAt",
        "detail.engagement.daysSinceLastSubmission",
    }
)


def key_paths(value: object, prefix: str = "") -> set[str]:
    """Every object key in a decoded JSON value, as a dotted path (``[]`` for list elements)."""
    if isinstance(value, dict):
        paths: set[str] = set()
        for key, item in value.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            paths |= {path, *key_paths(item, path)}
        return paths
    if isinstance(value, list):
        return {path for item in value for path in key_paths(item, f"{prefix}[]")}
    return set()


def test_t20_json_has_no_key_outside_dto(sm: sessionmaker[Session], client: TestClient) -> None:
    teacher, student = _world_with_roster_and_grant(sm)
    act_as(client, teacher, Role.teacher)
    # Give the teacher's acknowledgement a row, so a leak of it would show as a key.
    history = DbHistoryStore(sm).load(str(student))
    flag = assess_at_risk(history, targets={"0625": "A"}, now=_now()).flags[0]
    AtRiskAckService(sm, ClassService(sm)).acknowledge(
        teacher, Role.teacher, student, flag.reason, flag_fingerprint(flag)
    )

    response = client.get(f"/api/tutor/students/{student}")
    assert response.status_code == 200, response.text

    seen = key_paths(response.json())
    assert seen - T20_KEY_PATHS == set()  # nothing the SPEC does not name
    assert seen == T20_KEY_PATHS  # and every named path was really compared
    # Non-vacuity: >= 1 key compared in each of the nine objects the response nests.
    parents = {
        "",
        "detail",
        "detail.subjects[]",
        "detail.attempts[]",
        "detail.weaknesses[]",
        "detail.trend[]",
        "detail.atRiskFlags[]",
        "detail.atRiskFlags[].evidence",
        "detail.engagement",
    }
    per_parent = {parent: 0 for parent in parents}
    for path in seen:
        per_parent[path.rpartition(".")[0]] += 1
    assert all(count >= 1 for count in per_parent.values()), per_parent
    assert len(T20_KEY_PATHS) == 54  # 46 + 8 additive L8 keys


# ---------------------------------------------------------------------------
# 403 access_ended: one code, one body, every reason (SC-11)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ending",
    [
        "student_revoked",
        "block_revoked",
        "active_block_not_yet_swept",
        "tutor_suspended",
        "tutor_closed",
        "listing_rejected",
        "expired",
    ],
)
def test_authz_t20_reason_code_generic_access_ended(
    sm: sessionmaker[Session], client: TestClient, ending: str
) -> None:
    state = {
        "tutor_suspended": "suspended",
        "tutor_closed": "closed",
        "listing_rejected": "rejected",
    }.get(ending, "listed")
    tutor = add_tutor(sm, state=state)
    student = add_student(sm)
    revoked = {
        "student_revoked": GrantRevokeReason.student,
        "block_revoked": GrantRevokeReason.block,
        "tutor_suspended": GrantRevokeReason.tutor_suspended,
        "tutor_closed": GrantRevokeReason.tutor_closed,
    }.get(ending)
    add_grant(
        sm,
        student,
        tutor,
        revoked=revoked,
        created_ago=timedelta(days=10),
        expires_in=-timedelta(days=1) if ending == "expired" else None,
    )
    if ending in ("block_revoked", "active_block_not_yet_swept"):
        add_block(sm, student, tutor.user_id)
    act_as(client, tutor.user_id, Role.teacher)

    response = client.get(f"/api/tutor/students/{student}")

    assert response.status_code == 403
    assert response.json() == ACCESS_ENDED
    assert response.headers["cache-control"] == NO_STORE
    for word in ("block", "suspend", "revok", "closed", "expir", "reject"):
        assert word not in response.text.lower()
    assert audit_rows(sm) == []
    # T19 does not list the student either.
    listing = client.get("/api/tutor/students")
    assert listing.status_code == 200
    assert listing.json() == {"items": [], "nextCursor": None}


def test_t19_t20_404_no_tutor_profile(sm: sessionmaker[Session], client: TestClient) -> None:
    teacher = add_user(sm, Role.teacher)
    student = add_student(sm)
    act_as(client, teacher, Role.teacher)
    for path in ("/api/tutor/students", f"/api/tutor/students/{student}"):
        response = client.get(path)
        assert response.status_code == 404, path
        assert response.json()["detail"]["code"] == "no_tutor_profile"
        assert response.headers["cache-control"] == NO_STORE
    assert audit_rows(sm) == []


def test_t20_malformed_id_422_no_store(sm: sessionmaker[Session], client: TestClient) -> None:
    tutor = add_tutor(sm)
    act_as(client, tutor.user_id, Role.teacher)
    response = client.get("/api/tutor/students/not-a-uuid")
    assert response.status_code == 422
    assert response.headers["cache-control"] == NO_STORE
    assert audit_rows(sm) == []


# ---------------------------------------------------------------------------
# T19 and T20 success
# ---------------------------------------------------------------------------


def test_t20_success_shape_and_one_detail_row(
    sm: sessionmaker[Session], client: TestClient
) -> None:
    add_subject(sm, code="0625", name="Physics")
    tutor = add_tutor(sm)
    student = add_student(sm, display_name="amelia@example.com")  # never shown to a tutor
    seed_history(sm, student)
    grant = add_grant(sm, student, tutor)
    act_as(client, tutor.user_id, Role.teacher)

    response = client.get(f"/api/tutor/students/{student}")

    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"detail", "grantId", "grantedAt", "accessRecordedAt"}
    assert body["grantId"] == str(grant)
    assert body["detail"]["studentId"] == str(student)
    assert body["detail"]["displayName"].startswith("Student ")
    assert "@" not in response.text
    rows = audit_rows(sm)
    assert rows == [(grant, student, tutor.profile_id, "Sara M.", "detail")]
    with sm() as session:
        accessed = session.execute(
            sa.text("SELECT accessed_at FROM tutor_access_audit")
        ).scalar_one()
    assert body["accessRecordedAt"] == accessed.astimezone(UTC).isoformat()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", body["grantedAt"])  # a day (ID-9, F30-4)


def test_privacy_t19_t20_granted_at_is_tutor_zone_day(
    sm: sessionmaker[Session], client: TestClient
) -> None:
    """ID-9 (F30-4): T19 and T20 send the day the student shared, in the tutor's zone, no time.

    The grant is made at 22:30 UTC: already the next day in Cairo, still the same day in Los
    Angeles. So the day sent must follow ``tutor_profiles.zone``: not UTC, not a fixed zone.
    """
    add_subject(sm, code="0625", name="Physics")
    tutor = add_tutor(sm)
    student = add_student(sm)
    seed_history(sm, student)
    shared = datetime.combine((NOW - timedelta(days=3)).date(), time(22, 30), tzinfo=UTC)
    add_grant(sm, student, tutor, created_ago=NOW - shared)
    act_as(client, tutor.user_id, Role.teacher)

    def granted_days() -> tuple[str, str]:
        listing = client.get("/api/tutor/students")
        detail = client.get(f"/api/tutor/students/{student}")
        assert listing.status_code == 200, listing.text
        assert detail.status_code == 200, detail.text
        days = (listing.json()["items"][0]["grantedAt"], detail.json()["grantedAt"])
        for day in days:
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", day), day  # no "T", no clock time
        for response in (listing, detail):
            assert shared.isoformat() not in response.text
            assert shared.strftime("T%H:%M") not in response.text
        return days

    def day_in(zone: str) -> str:
        return shared.astimezone(ZoneInfo(zone)).date().isoformat()

    # Non-vacuity: the zone moves the day, and Cairo's day is not the UTC day.
    assert day_in("Africa/Cairo") != day_in("America/Los_Angeles")
    assert day_in("Africa/Cairo") != shared.date().isoformat()

    assert granted_days() == (day_in("Africa/Cairo"),) * 2
    with sm.begin() as session:
        session.execute(
            sa.text("UPDATE tutor_profiles SET zone = 'America/Los_Angeles' WHERE id = :t"),
            {"t": tutor.profile_id},
        )
    assert granted_days() == (day_in("America/Los_Angeles"),) * 2


def test_t19_lists_valid_grants_with_upcoming_counts_and_pages(
    sm: sessionmaker[Session], client: TestClient
) -> None:
    subject = add_subject(sm)
    tutor = add_tutor(sm, subjects=[subject])
    older = add_student(sm, display_name="Omar")
    newer = add_student(sm, display_name="Lina")
    older_grant = add_grant(sm, older, tutor, created_ago=timedelta(days=9))
    newer_grant = add_grant(sm, newer, tutor, created_ago=timedelta(days=2))
    add_grant(sm, add_student(sm), tutor, revoked=GrantRevokeReason.student)
    add_booking(
        sm,
        student=newer,
        tutor=tutor,
        subject=subject,
        state="accepted",
        ended_ago=-timedelta(days=3),
    )
    act_as(client, tutor.user_id, Role.teacher)

    first = client.get("/api/tutor/students", params={"limit": 1})
    assert first.status_code == 200, first.text
    assert first.headers["cache-control"] == NO_STORE
    page = first.json()
    assert page["items"] == [
        {
            "studentId": str(newer),
            "displayName": "Lina",
            "grantId": str(newer_grant),
            "grantedAt": page["items"][0]["grantedAt"],
            "upcomingSessions": 1,
        }
    ]
    second = client.get("/api/tutor/students", params={"limit": 1, "cursor": page["nextCursor"]})
    assert [i["grantId"] for i in second.json()["items"]] == [str(older_grant)]
    assert second.json()["items"][0]["upcomingSessions"] == 0
    assert second.json()["nextCursor"] is None
    assert sorted(r[1] for r in audit_rows(sm)) == sorted([newer, older])
    # O21: another list's cursor, or a tampered one, is a 422 and writes nothing.
    for bad in ("not-a-cursor", "eyJlIjoidHV0b3JfcmV2aWV3cyIsImsiOltdfQ"):
        refused = client.get("/api/tutor/students", params={"cursor": bad})
        assert refused.status_code == 422
        assert refused.json()["detail"]["code"] == "invalid_cursor"
    assert len(audit_rows(sm)) == 2
    assert client.get("/api/tutor/students", params={"limit": 51}).status_code == 422


def _decoded_cursor(token: str) -> str:
    """The JSON text inside a cursor, read the way any client could read it."""
    return base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode("utf-8")


def test_t19_cursor_carries_no_timestamp(sm: sessionmaker[Session], client: TestClient) -> None:
    """ID-9 (F30-6): every T19 ``nextCursor`` holds the endpoint tag and the last grant id only.

    A cursor that carried the sort key would hand the tutor the exact instant of each
    page's last grant (the hour a minor shared); the server reads the anchor's place
    itself instead, as the review lists do (SPEC §i.6, "Reviews (T12)"). The grants
    are made at 22:31:07.123456 UTC, so any clock time leaking into a cursor shows.
    """
    tutor = add_tutor(sm)
    instants = [
        datetime.combine((NOW - timedelta(days=days)).date(), time(22, 31, 7, 123456), tzinfo=UTC)
        for days in range(1, 6)
    ]
    grants = [add_grant(sm, add_student(sm), tutor, created_ago=NOW - at) for at in instants]
    act_as(client, tutor.user_id, Role.teacher)

    served: list[str] = []
    cursors: list[str] = []
    cursor: str | None = None
    while True:
        params: dict[str, str | int] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        response = client.get("/api/tutor/students", params=params)
        assert response.status_code == 200, response.text
        body = response.json()
        served += [item["grantId"] for item in body["items"]]
        cursor = body["nextCursor"]
        if cursor is None:
            break
        cursors.append(cursor)
        decoded = _decoded_cursor(cursor)
        assert not re.search(r"\d:\d", decoded), decoded  # no clock time of any form
        assert not re.search(r"\d{4}-\d{2}-\d{2}", decoded), decoded  # no date, no ISO instant
        for at in instants:
            assert at.isoformat() not in decoded
            assert str(int(at.timestamp())) not in decoded  # nor as epoch seconds
        assert json.loads(decoded) == {"e": STUDENTS_ENDPOINT, "k": [served[-1]]}

    # Non-vacuity: five grants at two a page hand out two cursors, and paging by
    # id alone still serves every grant once, newest first (``instants`` runs newest first).
    assert len(cursors) == 2
    assert served == [str(grant) for grant in grants]


def test_tutor_responses_never_reveal_parent_link_presence(
    sm: sessionmaker[Session], client: TestClient
) -> None:
    """SC-9: T19 and T20 read the same for a student with linked parents and without."""
    add_subject(sm, code="0625", name="Physics")
    tutor = add_tutor(sm)
    student = add_student(sm)
    seed_history(sm, student)
    add_grant(sm, student, tutor)
    act_as(client, tutor.user_id, Role.teacher)

    def scrubbed() -> tuple[object, object]:
        detail = client.get(f"/api/tutor/students/{student}").json()
        detail.pop("accessRecordedAt")
        return client.get("/api/tutor/students").json(), detail

    before = scrubbed()
    link_parent(sm, student)
    link_parent(sm, student)
    after = scrubbed()

    assert after == before
    assert "parent" not in str(after).lower()
