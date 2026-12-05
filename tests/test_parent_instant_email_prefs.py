"""Instant-email preferences: storage, API shape, role gating, link-independence."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from lemely.db.class_repo import ClassService
from lemely.db.models.enums import Role
from lemely.db.notification_prefs_repo import NotificationPreferencesService
from lemely.db.parent_instant_email_repo import (
    DEFAULT_INSTANT_ENABLED,
    INSTANT_KINDS,
    ParentInstantEmailService,
    instant_enabled_in_session,
)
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
    _seed_user,
    history_store,
    pg_sessionmaker,
    settings,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.orm import Session, sessionmaker

    from lemely.io.history_store import HistoryStore
    from lemely.runtime.config import Settings

PATH = "/api/me/notification-preferences"


@pytest.fixture
def client(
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


def test_default_is_opt_in(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    parent = _seed_user(pg_sessionmaker, Role.parent)
    assert DEFAULT_INSTANT_ENABLED is False
    assert ParentInstantEmailService(pg_sessionmaker).flags_for(parent) == {}
    with pg_sessionmaker() as session:
        assert instant_enabled_in_session(session, parent, "paper_marked") is False


def test_set_flag_upserts_and_is_per_parent(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    a = _seed_user(pg_sessionmaker, Role.parent)
    b = _seed_user(pg_sessionmaker, Role.parent)
    svc = ParentInstantEmailService(pg_sessionmaker)
    svc.set_flag(a, "paper_marked", True)
    svc.set_flag(a, "paper_marked", False)
    svc.set_flag(b, "look_at", True)
    assert svc.flags_for(a) == {"paper_marked": False}
    assert svc.flags_for(b) == {"look_at": True}
    with pg_sessionmaker() as session:
        assert instant_enabled_in_session(session, b, "look_at") is True
        assert instant_enabled_in_session(session, a, "look_at") is False


def test_unknown_kind_is_refused(pg_sessionmaker: sessionmaker[Session]) -> None:  # noqa: F811
    parent = _seed_user(pg_sessionmaker, Role.parent)
    with pytest.raises(ValueError, match="bogus"):
        ParentInstantEmailService(pg_sessionmaker).set_flag(parent, "bogus", True)


def test_get_returns_three_rows_for_a_parent_and_null_for_others(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    student = _seed_user(pg_sessionmaker, Role.student)
    _auth_as(client, parent, Role.parent)
    rows = client.get(PATH).json()["instantEmails"]
    assert [r["kind"] for r in rows] == list(INSTANT_KINDS)
    assert [r["label"] for r in rows] == [
        "A new paper is marked",
        "A message from a teacher",
        "Something to look at",
    ]
    assert all(r["enabled"] is False for r in rows)
    _auth_as(client, student, Role.student)
    assert client.get(PATH).json()["instantEmails"] is None


def test_put_one_kind_is_partial_and_isolated(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    svc = ParentInstantEmailService(pg_sessionmaker)
    svc.set_flag(parent, "look_at", True)
    _auth_as(client, parent, Role.parent)
    resp = client.put(PATH, json={"instantEmails": [{"kind": "paper_marked", "enabled": True}]})
    assert resp.status_code == 200
    by_kind = {r["kind"]: r["enabled"] for r in resp.json()["instantEmails"]}
    assert by_kind == {"paper_marked": True, "teacher_message": False, "look_at": True}
    assert svc.flags_for(parent) == {"look_at": True, "paper_marked": True}


def test_a_parent_with_no_linked_child_can_still_set_instant_emails(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    _auth_as(client, parent, Role.parent)
    body = client.get(PATH).json()
    assert body["weeklySummaries"] == []
    assert len(body["instantEmails"]) == 3


def test_put_is_422_for_non_parent_and_unknown_kind(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    student = _seed_user(pg_sessionmaker, Role.student)
    _auth_as(client, student, Role.student)
    body = {"instantEmails": [{"kind": "paper_marked", "enabled": True}]}
    resp = client.put(PATH, json=body)
    assert resp.status_code == 422
    assert resp.json()["detail"] == "instantEmails is only settable for the parent role."
    parent = _seed_user(pg_sessionmaker, Role.parent)
    _auth_as(client, parent, Role.parent)
    bad = {"instantEmails": [{"kind": "bogus", "enabled": True}]}
    assert client.put(PATH, json=bad).status_code == 422


def test_an_unknown_kind_writes_nothing(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    parent = _seed_user(pg_sessionmaker, Role.parent)
    _auth_as(client, parent, Role.parent)
    items = [{"kind": "paper_marked", "enabled": True}, {"kind": "bogus", "enabled": True}]
    assert client.put(PATH, json={"instantEmails": items}).status_code == 422
    assert ParentInstantEmailService(pg_sessionmaker).flags_for(parent) == {}


def test_a_parent_cannot_write_another_parents_flag(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    a = _seed_user(pg_sessionmaker, Role.parent)
    b = _seed_user(pg_sessionmaker, Role.parent)
    _auth_as(client, a, Role.parent)
    resp = client.put(PATH, json={"instantEmails": [{"kind": "look_at", "enabled": True}]})
    assert resp.status_code == 200
    svc = ParentInstantEmailService(pg_sessionmaker)
    assert svc.flags_for(a) == {"look_at": True}
    assert svc.flags_for(b) == {}
    _auth_as(client, b, Role.parent)
    rows = client.get(PATH).json()["instantEmails"]
    assert [r["enabled"] for r in rows] == [False, False, False]


@pytest.mark.parametrize("role", [Role.teacher, Role.school_admin, Role.platform_admin])
def test_put_is_422_for_every_other_role(
    client: TestClient,
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    role: Role,
) -> None:
    user = _seed_user(pg_sessionmaker, role)
    _auth_as(client, user, role)
    body = {"instantEmails": [{"kind": "paper_marked", "enabled": True}]}
    assert client.put(PATH, json=body).status_code == 422
    assert ParentInstantEmailService(pg_sessionmaker).flags_for(user) == {}
