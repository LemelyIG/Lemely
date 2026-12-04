"""``weeklySummaries`` on ``/api/me/notification-preferences`` (lane L11)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from lemely.db.class_repo import ClassService
from lemely.db.invite_repo import InviteService
from lemely.db.models.enums import Role
from lemely.db.notification_prefs_repo import NotificationPreferencesService
from lemely.db.parent_instant_email_repo import ParentInstantEmailService
from lemely.db.parent_repo import ParentLinkService
from lemely.db.parent_weekly_email_repo import ParentWeeklyEmailService
from lemely.db.student_profile_repo import StudentProfileService
from lemely.web import create_app
from lemely.web.deps import (
    get_class_service,
    get_history_store,
    get_notification_prefs_service,
    get_parent_instant_email_service,
    get_parent_link_service,
    get_parent_weekly_email_service,
    get_settings,
    get_student_profile_service,
)
from tests.test_web_parent import (  # noqa: F401
    _auth_as,
    _link,
    _paper,
    _seed_user,
    history_store,
    pg_sessionmaker,
    settings,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from httpx import Response
    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.history_store import HistoryStore
    from lemely.runtime.config import Settings

PATH = "/api/me/notification-preferences"


@pytest.fixture
def me_client(
    settings: Settings,  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_history_store] = lambda: history_store
    app.dependency_overrides[get_class_service] = lambda: ClassService(pg_sessionmaker)
    app.dependency_overrides[get_parent_link_service] = lambda: ParentLinkService(pg_sessionmaker)
    app.dependency_overrides[get_student_profile_service] = lambda: StudentProfileService(
        pg_sessionmaker
    )
    app.dependency_overrides[get_notification_prefs_service] = lambda: (
        NotificationPreferencesService(pg_sessionmaker)
    )
    app.dependency_overrides[get_parent_weekly_email_service] = lambda: ParentWeeklyEmailService(
        pg_sessionmaker
    )
    app.dependency_overrides[get_parent_instant_email_service] = lambda: ParentInstantEmailService(
        pg_sessionmaker
    )
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _family(sm: sessionmaker[Session], history: HistoryStore) -> tuple[uuid.UUID, uuid.UUID]:
    parent = _seed_user(sm, Role.parent)
    child = _seed_user(sm, Role.student, display_name="Omar")
    _link(sm, parent_id=parent, child_id=child)
    history.append(str(child), _paper(student_id=child))  # 0625 Physics
    history.append(str(child), _paper(student_id=child, subject_code="0580", topic="Vectors"))
    return parent, child


def test_parent_gets_one_row_per_child_subject_defaulting_on(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, history_store)
    _auth_as(me_client, parent, Role.parent)
    rows = me_client.get(PATH).json()["weeklySummaries"]
    assert [(r["childName"], r["subjectCode"], r["enabled"]) for r in rows] == [
        ("Omar", "0580", True),
        ("Omar", "0625", True),
    ]
    assert {r["childId"] for r in rows} == {str(child)}
    assert rows[1]["subjectName"] == "Physics"


def test_put_flips_one_flag_and_leaves_the_rest(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, history_store)
    _auth_as(me_client, parent, Role.parent)
    before = me_client.get(PATH).json()
    res = me_client.put(
        PATH,
        json={
            "weeklySummaries": [{"childId": str(child), "subjectCode": "0625", "enabled": False}]
        },
    )
    assert res.status_code == 200
    flags = {r["subjectCode"]: r["enabled"] for r in res.json()["weeklySummaries"]}
    assert flags == {"0580": True, "0625": False}
    assert res.json()["atRiskAlert"] == before["atRiskAlert"]


def test_put_without_the_field_does_not_touch_weekly_flags(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, history_store)
    ParentWeeklyEmailService(pg_sessionmaker).set_flags(parent, [(child, "0580", False)])
    _auth_as(me_client, parent, Role.parent)
    res = me_client.put(PATH, json={"atRiskAlert": False})
    flags = {r["subjectCode"]: r["enabled"] for r in res.json()["weeklySummaries"]}
    assert flags["0580"] is False


@pytest.mark.parametrize("case", ["unlinked", "revoked", "pending", "foreign", "nonexistent"])
def test_every_unlinked_child_is_one_identical_404_and_nothing_is_stored(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
    case: str,
) -> None:
    parent, _ = _family(pg_sessionmaker, history_store)
    child = uuid.uuid4()
    if case != "nonexistent":
        child = _seed_user(pg_sessionmaker, Role.student)
        history_store.append(str(child), _paper(student_id=child, subject_code="0580"))
    if case == "foreign":
        _link(pg_sessionmaker, parent_id=_seed_user(pg_sessionmaker, Role.parent), child_id=child)
    elif case == "revoked":
        _link(pg_sessionmaker, parent_id=parent, child_id=child)
        assert ParentLinkService(pg_sessionmaker).unlink(child, parent)
    elif case == "pending":
        InviteService(
            pg_sessionmaker, ClassService(pg_sessionmaker), ParentLinkService(pg_sessionmaker)
        ).mint_parent_invite(child, reusable=False)
    _auth_as(me_client, parent, Role.parent)

    def put(child_id: uuid.UUID) -> Response:
        return me_client.put(
            PATH,
            json={
                "weeklySummaries": [
                    {"childId": str(child_id), "subjectCode": "0580", "enabled": False}
                ]
            },
        )

    res, missing = put(child), put(uuid.uuid4())

    assert res.status_code == missing.status_code == 404
    assert res.json() == {"detail": "Not found"}
    assert res.content == missing.content
    assert dict(res.headers) == dict(missing.headers)
    assert ParentWeeklyEmailService(pg_sessionmaker).flags_for(parent) == {}


def test_a_subject_the_child_does_not_have_is_422(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, history_store)
    _auth_as(me_client, parent, Role.parent)
    res = me_client.put(
        PATH,
        json={
            "weeklySummaries": [{"childId": str(child), "subjectCode": "9709", "enabled": False}]
        },
    )
    assert res.status_code == 422


def test_malformed_child_id_is_422(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, _ = _family(pg_sessionmaker, history_store)
    _auth_as(me_client, parent, Role.parent)
    res = me_client.put(
        PATH,
        json={"weeklySummaries": [{"childId": "nope", "subjectCode": "0580", "enabled": False}]},
    )
    assert res.status_code == 422


@pytest.mark.parametrize("role", [Role.student, Role.teacher])
def test_other_roles_read_null_and_cannot_set_it(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    role: Role,
) -> None:
    user = _seed_user(pg_sessionmaker, role)
    _auth_as(me_client, user, role)
    assert me_client.get(PATH).json()["weeklySummaries"] is None
    res = me_client.put(
        PATH,
        json={
            "weeklySummaries": [
                {"childId": str(uuid.uuid4()), "subjectCode": "0580", "enabled": True}
            ]
        },
    )
    assert res.status_code == 422


def test_get_only_returns_linked_children_and_ignores_strangers_flags(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, history_store)
    stranger = _seed_user(pg_sessionmaker, Role.student, display_name="Stranger")
    history_store.append(str(stranger), _paper(student_id=stranger))
    _auth_as(me_client, parent, Role.parent)
    rows = me_client.get(PATH).json()["weeklySummaries"]
    assert {r["childId"] for r in rows} == {str(child)}


def test_a_mixed_batch_with_one_unlinked_child_stores_nothing(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, history_store)
    stranger = _seed_user(pg_sessionmaker, Role.student)
    _auth_as(me_client, parent, Role.parent)
    res = me_client.put(
        PATH,
        json={
            "weeklySummaries": [
                {"childId": str(child), "subjectCode": "0580", "enabled": False},
                {"childId": str(stranger), "subjectCode": "0580", "enabled": False},
            ]
        },
    )
    assert res.status_code == 404
    assert ParentWeeklyEmailService(pg_sessionmaker).flags_for(parent) == {}


def test_a_422_from_quiet_hours_leaves_the_weekly_flags_unchanged(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, history_store)
    _auth_as(me_client, parent, Role.parent)
    res = me_client.put(
        PATH,
        json={
            "weeklySummaries": [{"childId": str(child), "subjectCode": "0580", "enabled": False}],
            "quietHoursStart": "22:00",
        },
    )
    assert res.status_code == 422
    assert ParentWeeklyEmailService(pg_sessionmaker).flags_for(parent) == {}


def _weekly(child: uuid.UUID | str, code: str, enabled: bool) -> dict[str, object]:
    return {"childId": str(child), "subjectCode": code, "enabled": enabled}


def _nothing_was_stored(sm: sessionmaker[Session], parent: uuid.UUID) -> None:
    assert NotificationPreferencesService(sm).get(parent).grade_ready is True
    assert ParentWeeklyEmailService(sm).flags_for(parent) == {}
    assert ParentInstantEmailService(sm).flags_for(parent) == {}


def test_a_repeated_child_and_subject_is_422_and_stores_nothing(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, history_store)
    _auth_as(me_client, parent, Role.parent)
    res = me_client.put(
        PATH,
        json={
            "gradeReady": False,
            "weeklySummaries": [_weekly(child, "0580", False), _weekly(child, "0580", True)],
        },
    )
    assert res.status_code == 422
    _nothing_was_stored(pg_sessionmaker, parent)


def test_a_repeat_spelled_with_a_different_case_is_still_a_repeat(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    parent, child = _family(pg_sessionmaker, history_store)
    _auth_as(me_client, parent, Role.parent)
    res = me_client.put(
        PATH,
        json={
            "gradeReady": False,
            "weeklySummaries": [
                _weekly(str(child).lower(), "0580", False),
                _weekly(str(child).upper(), "0580", False),
            ],
        },
    )
    assert res.status_code == 422
    _nothing_was_stored(pg_sessionmaker, parent)


def test_the_same_subject_for_two_children_is_not_a_repeat(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    """Non-vacuity: the rejection is about the pair, not about a subject appearing twice."""
    parent, child = _family(pg_sessionmaker, history_store)
    sibling = _seed_user(pg_sessionmaker, Role.student, display_name="Lina")
    _link(pg_sessionmaker, parent_id=parent, child_id=sibling)
    history_store.append(str(sibling), _paper(student_id=sibling, subject_code="0580"))
    _auth_as(me_client, parent, Role.parent)
    res = me_client.put(
        PATH,
        json={"weeklySummaries": [_weekly(child, "0580", False), _weekly(sibling, "0580", False)]},
    )
    assert res.status_code == 200
    assert len(ParentWeeklyEmailService(pg_sessionmaker).flags_for(parent)) == 2


def test_a_failed_weekly_write_rolls_the_ordinary_preferences_back(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent, child = _family(pg_sessionmaker, history_store)
    real = ParentWeeklyEmailService.set_flags

    def write_then_fail(self: ParentWeeklyEmailService, *args: object, **kwargs: object) -> None:
        real(self, *args, **kwargs)  # type: ignore[arg-type]
        raise RuntimeError("the weekly write failed after it had written")

    monkeypatch.setattr(ParentWeeklyEmailService, "set_flags", write_then_fail)
    _auth_as(me_client, parent, Role.parent)
    res = me_client.put(
        PATH,
        json={"gradeReady": False, "weeklySummaries": [_weekly(child, "0580", False)]},
    )
    assert res.status_code == 500
    _nothing_was_stored(pg_sessionmaker, parent)


def test_a_failed_instant_write_rolls_back_everything_before_it(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent, child = _family(pg_sessionmaker, history_store)
    real = ParentInstantEmailService.set_flag

    def fail_on_the_second(
        self: ParentInstantEmailService, parent_id: object, kind: str, *args: object, **kw: object
    ) -> None:
        real(self, parent_id, kind, *args, **kw)  # type: ignore[arg-type]
        if kind == "look_at":
            raise RuntimeError("the second instant write failed")

    monkeypatch.setattr(ParentInstantEmailService, "set_flag", fail_on_the_second)
    _auth_as(me_client, parent, Role.parent)
    res = me_client.put(
        PATH,
        json={
            "gradeReady": False,
            "weeklySummaries": [_weekly(child, "0580", False)],
            "instantEmails": [
                {"kind": "paper_marked", "enabled": True},
                {"kind": "look_at", "enabled": True},
            ],
        },
    )
    assert res.status_code == 500
    _nothing_was_stored(pg_sessionmaker, parent)


def test_a_clean_put_stores_the_preferences_weekly_and_instant_flags_together(
    me_client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    history_store: HistoryStore,  # noqa: F811
) -> None:
    """Non-vacuity for the rollback tests: without a failure everything is stored."""
    parent, child = _family(pg_sessionmaker, history_store)
    _auth_as(me_client, parent, Role.parent)
    res = me_client.put(
        PATH,
        json={
            "gradeReady": False,
            "weeklySummaries": [_weekly(child, "0580", False)],
            "instantEmails": [{"kind": "paper_marked", "enabled": True}],
        },
    )
    assert res.status_code == 200
    assert NotificationPreferencesService(pg_sessionmaker).get(parent).grade_ready is False
    assert ParentWeeklyEmailService(pg_sessionmaker).flags_for(parent) == {(child, "0580"): False}
    assert ParentInstantEmailService(pg_sessionmaker).flags_for(parent) == {"paper_marked": True}
