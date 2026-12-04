"""Missing pages B8 slice 6: the admin switches, their audit history and the drain at the route.

Contract: ``.superpowers/sdd/s6-contract.md``. What this file proves:

* platform admin only on every route (teacher, student, parent and school admin 403; anonymous
  401), ``private, no-store`` on every answer;
* switch on and off, a no-op that writes no audit row, ``drain_pending``, ``not_found`` and
  body validation (blank, too long, NUL, unknown field);
* one append-only ``admin_audit_log`` row per real change, in the same transaction, with
  before/after state and epoch; history newest first, 25 per page, keyset cursor, admin name;
* the drain preview (counts only, notices split by role, no ids) and the drain loop: one commit
  per batch, a time budget, totals, one audit row per call, ``drain_blocked`` and ``busy_retry``;
* purging an admin or a user still works with these audit rows.

The database is one throwaway per module, migrated with alembic (``admin_audit_log`` has no ORM
model, so ``Base.metadata`` alone would not build it).
"""

from __future__ import annotations

import os
import threading
import uuid
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from psycopg.errors import DeadlockDetected
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.auth.tokens import mint_access_token
from lemely.db import missing_pages_admin_repo as admin_repo
from lemely.db import missing_pages_drain as drain_module
from lemely.db.missing_pages_repo import MAIN_SWITCH, MCQ_SWITCH
from lemely.db.models.enums import Role
from lemely.db.user_purge import execute_purge, plan_purge
from lemely.runtime.config import AccessSettings, DatabaseSettings, Settings
from lemely.web.app import create_app
from lemely.web.deps import get_settings, get_user_mirror
from lemely.web.routers import admin_missing_pages as routes
from tests.ci_gate import require_or_fail_in_ci
from tests.test_missing_pages_drain import OwnUpload, Paper
from tests.test_web_notify_seams import _PgUserMirror
from tests.tutoring_db import act_as, anonymous

if TYPE_CHECKING:
    from collections.abc import Iterator

NO_STORE = "private, no-store"
BASE = "/api/admin/missing-pages"
REASON = "Pilot paused while we check the MCQ reader."

# --- plumbing -----------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def sm() -> Iterator[sessionmaker[Session]]:
    """One throwaway database for the module, migrated to head."""
    base_url = DatabaseSettings().url
    server_url = make_url(base_url).set(database="postgres")
    reachable = True
    try:
        probe = create_engine(server_url)
        with probe.connect():
            pass
        probe.dispose()
    except OperationalError:
        reachable = False
    require_or_fail_in_ci(reachable, "local Postgres not reachable")
    admin = create_engine(server_url, isolation_level="AUTOCOMMIT")
    dbname = f"lemely_s6_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))
    url = make_url(base_url).set(database=dbname)
    rendered = url.render_as_string(hide_password=False)
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", rendered)
    # env.py re-derives the URL from settings, so point the env var at the throwaway database.
    previous = os.environ.get("LEMELY_DATABASE__URL")
    os.environ["LEMELY_DATABASE__URL"] = rendered
    try:
        command.upgrade(cfg, "head")
    finally:
        if previous is None:
            os.environ.pop("LEMELY_DATABASE__URL", None)
        else:
            os.environ["LEMELY_DATABASE__URL"] = previous
    engine = create_engine(url)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


@pytest.fixture(autouse=True)
def _clean(sm: sessionmaker[Session]) -> None:
    """Empty users (and everything hanging off them) and put both switches back as seeded."""
    with sm.begin() as session:
        session.execute(sa.text("TRUNCATE admin_audit_log, users CASCADE"))
        session.execute(
            sa.text(
                "INSERT INTO feature_switches (name) VALUES ('missing_pages'), "
                "('missing_pages_mcq') ON CONFLICT (name) DO UPDATE SET enabled = false, "
                "epoch = 0, pending_drain_epoch = NULL, changed_by = NULL, reason = NULL"
            )
        )


@pytest.fixture
def auth_settings() -> Settings:
    return Settings(access=AccessSettings())


@pytest.fixture
def client(sm: sessionmaker[Session], auth_settings: Settings) -> Iterator[TestClient]:
    app = create_app()
    app.dependency_overrides[routes.get_missing_pages_admin_sessionmaker] = lambda: sm
    app.dependency_overrides[get_user_mirror] = lambda: _PgUserMirror(sm)
    app.dependency_overrides[get_settings] = lambda: auth_settings
    test_client = TestClient(app)
    yield test_client
    app.dependency_overrides.clear()


def _add_user(
    sm: sessionmaker[Session],
    role: Role,
    *,
    name: str | None = None,
    email: str | None = None,
    verified: bool = True,
) -> uuid.UUID:
    uid = uuid.uuid4()
    with sm.begin() as session:
        session.execute(
            sa.text(
                "INSERT INTO users (id, email, role, display_name, email_verified_at) "
                "VALUES (:i, :e, :r, :n, :v)"
            ),
            {
                "i": uid,
                "e": email or f"{uid}@example.com",
                "r": role.value,
                "n": name,
                "v": datetime.now(UTC) if verified else None,
            },
        )
    return uid


@pytest.fixture
def admin(sm: sessionmaker[Session], client: TestClient) -> uuid.UUID:
    admin_id = _add_user(sm, Role.platform_admin, name="Ada Admin")
    act_as(client, admin_id, Role.platform_admin)
    return admin_id


def _audit_rows(sm: sessionmaker[Session]) -> list[dict[str, Any]]:
    with sm() as session:
        rows = session.execute(
            sa.text("SELECT * FROM admin_audit_log ORDER BY created_at, id")
        ).mappings()
        return [dict(row) for row in rows]


def _switch_row(sm: sessionmaker[Session], name: str) -> dict[str, Any]:
    with sm() as session:
        row = session.execute(
            sa.text("SELECT * FROM feature_switches WHERE name = :n"), {"n": name}
        ).mappings()
        return dict(row.one())


def _set(sm: sessionmaker[Session], name: str, **values: object) -> None:
    assignments = ", ".join(f"{key} = :{key}" for key in values)
    with sm.begin() as session:
        session.execute(
            sa.text(f"UPDATE feature_switches SET {assignments} WHERE name = :name"),  # noqa: S608
            {"name": name, **values},
        )


def _off_and_draining(sm: sessionmaker[Session], name: str = MAIN_SWITCH, epoch: int = 1) -> None:
    _set(sm, name, enabled=False, epoch=epoch, pending_drain_epoch=epoch)


def _post_switch(client: TestClient, name: str, enabled: bool, reason: str = REASON) -> Any:
    return client.post(f"{BASE}/switches/{name}", json={"enabled": enabled, "reason": reason})


def _drain(
    client: TestClient, name: str = MAIN_SWITCH, reason: str = REASON, epoch: int = 1
) -> Any:
    return client.post(f"{BASE}/switches/{name}/drain", json={"reason": reason, "epoch": epoch})


# --- authorization -----------------------------------------------------------------------------

ROUTES = (
    ("GET", BASE, None),
    ("GET", f"{BASE}/history", None),
    ("POST", f"{BASE}/switches/{MAIN_SWITCH}", {"enabled": True, "reason": REASON}),
    ("GET", f"{BASE}/switches/{MAIN_SWITCH}/drain-preview", None),
    ("POST", f"{BASE}/switches/{MAIN_SWITCH}/drain", {"reason": REASON, "epoch": 1}),
)


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
@pytest.mark.parametrize("role", [Role.teacher, Role.student, Role.parent, Role.school_admin])
def test_every_route_refuses_a_non_admin(
    sm: sessionmaker[Session],
    client: TestClient,
    method: str,
    path: str,
    body: dict[str, object] | None,
    role: Role,
) -> None:
    act_as(client, _add_user(sm, role), role)
    response = client.request(method, path, json=body)
    assert response.status_code == 403, response.text
    assert response.headers["Cache-Control"] == NO_STORE
    assert _audit_rows(sm) == []
    assert _switch_row(sm, MAIN_SWITCH)["enabled"] is False


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
@pytest.mark.parametrize("stored", [Role.teacher, None])
def test_every_route_refuses_a_demoted_admins_live_token(
    sm: sessionmaker[Session],
    client: TestClient,
    method: str,
    path: str,
    body: dict[str, object] | None,
    stored: Role | None,
    auth_settings: Settings,
) -> None:
    """The token still says platform admin; the stored role (or a missing row) says no."""
    _off_and_draining(sm)
    uid = _add_user(sm, Role.platform_admin)
    token = mint_access_token(
        user_id=uid, settings=auth_settings, app_role=Role.platform_admin.value, provider="email"
    )
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get(BASE, headers=headers).status_code == 200
    with sm.begin() as session:
        if stored is None:
            session.execute(sa.text("DELETE FROM users WHERE id = :id"), {"id": uid})
        else:
            session.execute(
                sa.text("UPDATE users SET role = :role WHERE id = :id"),
                {"role": stored.value, "id": uid},
            )
    response = client.request(method, path, json=body, headers=headers)
    assert response.status_code == 403, response.text
    assert response.headers["Cache-Control"] == NO_STORE
    assert _audit_rows(sm) == []
    assert _switch_row(sm, MAIN_SWITCH)["pending_drain_epoch"] == 1


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_every_route_refuses_an_anonymous_caller(
    sm: sessionmaker[Session],
    client: TestClient,
    method: str,
    path: str,
    body: dict[str, object] | None,
) -> None:
    anonymous(client)
    response = client.request(method, path, json=body)
    assert response.status_code == 401, response.text
    assert response.headers["Cache-Control"] == NO_STORE
    assert _audit_rows(sm) == []


# --- reading the switches ----------------------------------------------------------------------


def test_the_overview_lists_both_switches_and_an_empty_history(
    client: TestClient, admin: uuid.UUID
) -> None:
    response = client.get(BASE)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == NO_STORE
    body = response.json()
    assert [s["name"] for s in body["switches"]] == [MAIN_SWITCH, MCQ_SWITCH]
    first = body["switches"][0]
    assert first["enabled"] is False
    assert first["draining"] is False
    assert first["epoch"] == 0
    assert first["changedBy"] is None
    assert first["missing"] is False
    assert first["changedAt"] is not None
    assert body["history"] == {"rows": [], "nextCursor": None}


def test_a_missing_switch_row_reads_as_off_and_missing(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    with sm.begin() as session:
        session.execute(sa.text("DELETE FROM feature_switches WHERE name = :n"), {"n": MCQ_SWITCH})
    body = client.get(BASE).json()
    assert body["switches"][1] == {
        "name": MCQ_SWITCH,
        "enabled": False,
        "draining": False,
        "epoch": 0,
        "changedAt": None,
        "changedBy": None,
        "missing": True,
    }
    response = _post_switch(client, MCQ_SWITCH, True)
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"
    assert _audit_rows(sm) == []


# --- switching ---------------------------------------------------------------------------------


def test_switch_on_and_off_each_write_one_audit_row(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    response = _post_switch(client, MAIN_SWITCH, True)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == NO_STORE
    body = response.json()
    assert body["enabled"] is True
    assert body["draining"] is False
    assert body["epoch"] == 0
    assert body["changedBy"] == {"id": str(admin), "name": "Ada Admin"}
    assert body["missing"] is False

    response = _post_switch(client, MAIN_SWITCH, False, reason="  Stop it.  ")
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["enabled"], body["draining"], body["epoch"]) == (False, True, 1)

    rows = _audit_rows(sm)
    assert [r["action"] for r in rows] == ["switch_on", "switch_off"]
    target = uuid.uuid5(admin_repo.SWITCH_TARGET_NAMESPACE, MAIN_SWITCH)
    for row in rows:
        assert row["admin_user_id"] == admin
        assert row["target_kind"] == "feature_switch"
        assert row["target_id"] == target
    assert rows[0]["reason"] == REASON
    assert rows[0]["before"] == {"enabled": False, "draining": False, "epoch": 0}
    assert rows[0]["after"] == {"enabled": True, "draining": False, "epoch": 0}
    assert rows[1]["reason"] == "Stop it."
    assert rows[1]["before"] == {"enabled": True, "draining": False, "epoch": 0}
    assert rows[1]["after"] == {"enabled": False, "draining": True, "epoch": 1}

    stored = _switch_row(sm, MAIN_SWITCH)
    assert stored["changed_by"] == admin
    assert stored["reason"] == "Stop it."
    # The MCQ switch is untouched and its target id differs.
    assert _switch_row(sm, MCQ_SWITCH)["enabled"] is False
    assert admin_repo.switch_target_id(MCQ_SWITCH) != target


def test_the_switch_target_ids_are_fixed() -> None:
    """Changing the namespace would orphan every stored history row."""
    assert str(admin_repo.switch_target_id(MAIN_SWITCH)) == "b71538cc-902c-5898-888c-fe97f5ff250d"
    assert str(admin_repo.switch_target_id(MCQ_SWITCH)) == "87d44747-8d01-5225-ab47-ad0375ffd97d"


def test_the_same_state_again_changes_nothing_and_writes_no_audit_row(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    off = _post_switch(client, MAIN_SWITCH, False)  # seeded off: a no-op
    assert off.status_code == 200, off.text
    assert off.json()["epoch"] == 0
    assert _audit_rows(sm) == []
    assert _post_switch(client, MAIN_SWITCH, True).status_code == 200
    again = _post_switch(client, MAIN_SWITCH, True)
    assert again.status_code == 200
    assert again.json()["enabled"] is True
    assert len(_audit_rows(sm)) == 1


def test_turning_on_while_a_drain_is_pending_is_refused(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    _off_and_draining(sm)
    response = _post_switch(client, MAIN_SWITCH, True)
    assert response.status_code == 409
    assert response.headers["Cache-Control"] == NO_STORE
    assert response.json()["detail"]["code"] == "drain_pending"
    assert _audit_rows(sm) == []
    assert _switch_row(sm, MAIN_SWITCH)["enabled"] is False


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("POST", "", {"enabled": True, "reason": REASON}),
        ("GET", "/drain-preview", None),
        ("POST", "/drain", {"reason": REASON, "epoch": 1}),
    ],
)
def test_an_unknown_switch_name_is_not_found(
    client: TestClient, admin: uuid.UUID, method: str, suffix: str, body: object
) -> None:
    response = client.request(method, f"{BASE}/switches/other_feature{suffix}", json=body)
    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"


@pytest.mark.parametrize(
    "body",
    [
        {"enabled": True, "reason": ""},
        {"enabled": True, "reason": "   \t\n"},
        {"enabled": True, "reason": "x" * 501},
        {"enabled": True, "reason": "bad\x00reason"},
        {"enabled": True},
        {"reason": REASON},
        {"enabled": "maybe", "reason": REASON},
        {"enabled": True, "reason": REASON, "epoch": 3},
    ],
)
def test_a_bad_switch_body_is_422(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID, body: object
) -> None:
    response = client.post(f"{BASE}/switches/{MAIN_SWITCH}", json=body)
    assert response.status_code == 422, response.text
    assert response.headers["Cache-Control"] == NO_STORE
    assert _audit_rows(sm) == []
    assert _switch_row(sm, MAIN_SWITCH)["enabled"] is False


def test_a_reason_of_exactly_500_characters_is_accepted(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    assert _post_switch(client, MAIN_SWITCH, True, reason="x" * 500).status_code == 200
    assert _audit_rows(sm)[0]["reason"] == "x" * 500


@pytest.mark.parametrize(
    "body",
    [
        {"reason": "  ", "epoch": 1},
        {"reason": "x" * 501, "epoch": 1},
        {},
        {"reason": REASON},
        {"epoch": 1},
        {"reason": REASON, "epoch": -1},
        {"reason": REASON, "epoch": "one"},
        {"reason": REASON, "epoch": 1.5},
        {"reason": REASON, "epoch": True},
        {"reason": REASON, "epoch": 1, "batch": 5},
    ],
)
def test_a_bad_drain_body_is_422(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID, body: object
) -> None:
    _off_and_draining(sm)
    response = client.post(f"{BASE}/switches/{MAIN_SWITCH}/drain", json=body)
    assert response.status_code == 422, response.text
    assert response.headers["Cache-Control"] == NO_STORE
    assert _audit_rows(sm) == []
    assert _switch_row(sm, MAIN_SWITCH)["pending_drain_epoch"] == 1


def test_an_audit_failure_rolls_the_switch_change_back(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same transaction: no change lands without its audit row."""

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("audit down")

    monkeypatch.setattr(routes.admin_repo, "record", broken)
    with pytest.raises(RuntimeError, match="audit down"):
        _post_switch(client, MAIN_SWITCH, True)
    assert _switch_row(sm, MAIN_SWITCH)["enabled"] is False


# --- history -----------------------------------------------------------------------------------


def test_history_pages_newest_first_with_a_cursor(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    other = _add_user(sm, Role.platform_admin, name=None, email="ops@example.com")
    with sm.begin() as session:
        for i in range(30):
            admin_repo.record(
                session,
                admin_id=admin if i % 2 else other,
                action="switch_on",
                switch=MCQ_SWITCH if i % 3 else MAIN_SWITCH,
                reason=f"change {i}",
                before={"enabled": False, "draining": False, "epoch": i},
                after={"enabled": True, "draining": False, "epoch": i},
            )

    first = client.get(BASE).json()["history"]
    assert len(first["rows"]) == 25
    assert first["rows"][0]["reason"] == "change 29"
    assert first["nextCursor"] is not None
    page = client.get(f"{BASE}/history", params={"cursor": first["nextCursor"]})
    assert page.status_code == 200
    assert page.headers["Cache-Control"] == NO_STORE
    second = page.json()
    assert [r["reason"] for r in second["rows"]] == [f"change {i}" for i in range(4, -1, -1)]
    assert second["nextCursor"] is None
    reasons = [r["reason"] for r in first["rows"] + second["rows"]]
    assert reasons == [f"change {i}" for i in range(29, -1, -1)]

    top = first["rows"][0]
    assert top["admin"] == {"id": str(admin), "name": "Ada Admin"}
    assert top["switch"] == MCQ_SWITCH
    assert top["action"] == "switch_on"
    assert top["before"] == {"enabled": False, "draining": False, "epoch": 29}
    assert top["after"]["epoch"] == 29
    assert set(top) == {
        "id",
        "at",
        "lastAt",
        "admin",
        "switch",
        "action",
        "before",
        "after",
        "reason",
    }
    assert top["lastAt"] == top["at"]
    # No display name: the admin's email stands in.
    assert first["rows"][1]["admin"] == {"id": str(other), "name": "ops@example.com"}
    # The no-cursor history route is the first page.
    assert client.get(f"{BASE}/history").json() == first


def test_history_shows_only_switch_rows(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    with sm.begin() as session:
        session.execute(
            sa.text(
                "INSERT INTO admin_audit_log (admin_user_id, action, target_kind, target_id, "
                "reason) VALUES (:a, 'customer.grant', 'user', :a, 'billing')"
            ),
            {"a": admin},
        )
    assert _post_switch(client, MAIN_SWITCH, True).status_code == 200
    rows = client.get(BASE).json()["history"]["rows"]
    assert [r["action"] for r in rows] == ["switch_on"]


@pytest.mark.parametrize("cursor", ["not-a-cursor", "e30", "x" * 600])
def test_a_bad_history_cursor_is_422_invalid(
    client: TestClient, admin: uuid.UUID, cursor: str
) -> None:
    response = client.get(f"{BASE}/history", params={"cursor": cursor})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid"


def test_another_lists_cursor_is_refused(client: TestClient, admin: uuid.UUID) -> None:
    from lemely.core.keyset import encode_cursor

    foreign = encode_cursor("tutors", [datetime.now(UTC), uuid.uuid4()])
    response = client.get(f"{BASE}/history", params={"cursor": foreign})
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "invalid"


# --- drain preview -----------------------------------------------------------------------------


@pytest.mark.parametrize(("delivery", "students"), [(False, 0), (True, 1)])
def test_the_preview_counts_without_ids_and_splits_notices_by_role(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    delivery: bool,
    students: int,
) -> None:
    """A teacher paper's student is told only once teacher-to-student delivery exists (D4)."""
    monkeypatch.setattr(drain_module, "TEACHER_STUDENT_DELIVERY", delivery)
    _off_and_draining(sm)
    own = OwnUpload(sm)
    own.publish(own.generation(state="current"))
    paper = Paper(sm)
    paper.publish(paper.generation(state="current"))
    paper.generation(state="claimed", number=2, lane="side")

    response = client.get(f"{BASE}/switches/{MAIN_SWITCH}/drain-preview")
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == NO_STORE
    assert response.json() == {
        "epoch": 1,
        "pending": True,
        "records": 2,
        "livePublications": 2,
        "restorablePublications": 0,
        "generationsToWithdraw": 2,
        "claimsToSupersede": 1,
        "blockers": 0,
        "notices": 2 + students,
        "owners": 2,
        "students": students,
    }
    assert _audit_rows(sm) == []


def test_the_preview_of_a_switch_that_is_on_is_not_draining(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    _set(sm, MAIN_SWITCH, enabled=True)
    response = client.get(f"{BASE}/switches/{MAIN_SWITCH}/drain-preview")
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "not_draining"


# --- drain -------------------------------------------------------------------------------------


def test_the_drain_runs_to_done_writes_one_audit_row_and_lets_the_switch_on(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    _off_and_draining(sm, epoch=4)
    own = OwnUpload(sm)
    own.publish(own.generation(state="current"))
    paper = Paper(sm)
    paper.publish(paper.generation(state="current"))

    response = _drain(client, epoch=4)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == NO_STORE
    assert response.json() == {
        "epoch": 4,
        "done": True,
        "remaining": 0,
        "records": 2,
        "publicationsRetired": 2,
        "restorableFinalised": 0,
        "generationsWithdrawn": 2,
        "claimsSuperseded": 0,
        "runsReleased": 0,
        "notices": 2,  # owners only while TEACHER_STUDENT_DELIVERY is off
    }
    assert _switch_row(sm, MAIN_SWITCH)["pending_drain_epoch"] is None
    rows = _audit_rows(sm)
    assert len(rows) == 1
    row = rows[0]
    assert row["action"] == "drain"
    assert row["target_kind"] == "feature_switch"
    assert row["target_id"] == admin_repo.switch_target_id(MAIN_SWITCH)
    assert row["admin_user_id"] == admin
    assert row["reason"] == REASON
    assert row["before"] == {"enabled": False, "draining": True, "epoch": 4}
    assert row["after"]["enabled"] is False
    assert row["after"]["draining"] is False
    assert row["after"]["epoch"] == 4
    assert row["after"]["done"] is True
    assert row["after"]["records"] == 2
    assert row["after"]["runsReleased"] == 0
    assert uuid.UUID(row["after"]["callId"])

    history = client.get(BASE).json()["history"]["rows"]
    assert history[0]["action"] == "drain"
    assert history[0]["after"]["done"] is True
    assert history[0]["after"]["records"] == 2

    assert _post_switch(client, MAIN_SWITCH, True).status_code == 200


def test_a_drain_of_a_switch_that_is_on_is_not_draining(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    _set(sm, MAIN_SWITCH, enabled=True)
    response = _drain(client)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "not_draining"
    assert _audit_rows(sm) == []


def _live_publications(sm: sessionmaker[Session]) -> int:
    with sm() as session:
        return int(
            session.execute(
                sa.text("SELECT count(*) FROM result_publications WHERE retired_at IS NULL")
            ).scalar_one()
        )


def _batches_of_one(monkeypatch: pytest.MonkeyPatch, calls: list[int]) -> None:
    """Run the real drain one record per batch, noting each batch's transaction id."""
    real = drain_module.drain

    def one(session: Session, name: str, *, actor_id: uuid.UUID | None, epoch: int) -> Any:
        calls.append(int(session.execute(sa.text("SELECT txid_current()")).scalar_one()))
        return real(session, name, actor_id=actor_id, epoch=epoch, batch_size=1)

    monkeypatch.setattr(routes, "run_drain_batch", one)


def test_the_drain_commits_each_batch(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _off_and_draining(sm)
    for _ in range(3):
        own = OwnUpload(sm)
        own.publish(own.generation(state="current"))
    calls: list[int] = []
    _batches_of_one(monkeypatch, calls)

    body = _drain(client).json()
    assert body["done"] is True
    assert body["records"] == 3
    assert body["publicationsRetired"] == 3
    assert len(calls) == 3
    assert len(set(calls)) == 3  # one transaction per batch
    rows = _audit_rows(sm)
    assert [r["after"]["records"] for r in rows] == [1, 1, 1]  # one row per batch, its own count
    assert len({r["after"]["callId"] for r in rows}) == 1
    assert [r["after"]["done"] for r in rows] == [False, False, True]
    assert rows[0]["before"]["draining"] is True


def test_history_shows_one_entry_per_drain_call(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Batch rows of one call fold into one entry: records summed, first and last time."""
    _off_and_draining(sm)
    for _ in range(3):
        own = OwnUpload(sm)
        own.publish(own.generation(state="current"))
    calls: list[int] = []
    _batches_of_one(monkeypatch, calls)
    monkeypatch.setattr(routes, "DRAIN_TIME_BUDGET_S", 0.0)
    assert _drain(client).json()["records"] == 1
    monkeypatch.setattr(routes, "DRAIN_TIME_BUDGET_S", 20.0)
    assert _drain(client).json()["records"] == 2
    assert _post_switch(client, MAIN_SWITCH, True).status_code == 200
    assert len(_audit_rows(sm)) == 4

    rows = client.get(BASE).json()["history"]["rows"]
    assert [r["action"] for r in rows] == ["switch_on", "drain", "drain"]
    second, first = rows[1], rows[2]
    assert second["after"] == {
        "enabled": False,
        "draining": False,
        "epoch": 1,
        "done": True,
        "records": 2,
    }
    assert second["before"] == {"enabled": False, "draining": True, "epoch": 1}
    assert second["at"] < second["lastAt"]
    assert first["after"]["records"] == 1
    assert first["after"]["done"] is False
    assert first["at"] == first["lastAt"]

    # Paging walks calls, not batch rows: one call per page, each exactly once.
    with sm() as session:
        page, key = admin_repo.history_page(session, after=None, limit=1)
        seen = [page[0].action]
        while key is not None:
            page, key = admin_repo.history_page(session, after=key, limit=1)
            seen.append(page[0].action)
    assert seen == ["switch_on", "drain", "drain"]


def test_a_call_straddling_a_page_boundary_appears_once_on_its_first_rows_page(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    """A call whose batch rows sit either side of the 25th entry is one entry, on page one.

    Its first row is older than 24 switch rows and its last row is newer than one more, so a
    row-level page cut would split it; grouping keys it by its first row only.
    """
    call = str(uuid.uuid4())

    def switch_rows(session: Session, start: int, count: int) -> None:
        for i in range(start, start + count):
            admin_repo.record(
                session,
                admin_id=admin,
                action="switch_on",
                switch=MCQ_SWITCH,
                reason=f"change {i}",
                before={"enabled": False, "draining": False, "epoch": i},
                after={"enabled": True, "draining": False, "epoch": i},
            )

    def batch(session: Session, records: int, *, done: bool) -> None:
        admin_repo.record(
            session,
            admin_id=admin,
            action="drain",
            switch=MAIN_SWITCH,
            reason="drain call",
            before={"enabled": False, "draining": True, "epoch": 1},
            after={
                "enabled": False,
                "draining": not done,
                "epoch": 1,
                "done": done,
                "records": records,
                "callId": call,
            },
        )

    with sm.begin() as session:
        switch_rows(session, 0, 1)  # oldest: page two
        batch(session, 2, done=False)  # the call's first row: entry 25 of page one
        switch_rows(session, 1, 10)
        batch(session, 3, done=True)  # the call's last row, among page one's rows
        switch_rows(session, 11, 14)

    first = client.get(BASE).json()["history"]
    assert len(first["rows"]) == 25
    drains = [r for r in first["rows"] if r["action"] == "drain"]
    assert len(drains) == 1
    assert first["rows"][-1] == drains[0]  # sorted by its first row, the oldest on the page
    assert drains[0]["after"]["records"] == 5
    assert drains[0]["after"]["done"] is True
    assert drains[0]["at"] < drains[0]["lastAt"]
    assert first["nextCursor"] is not None

    second = client.get(f"{BASE}/history", params={"cursor": first["nextCursor"]}).json()
    assert [r["reason"] for r in second["rows"]] == ["change 0"]
    assert second["nextCursor"] is None


def test_an_unexpected_error_in_a_later_batch_keeps_the_earlier_batchs_audit_row(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _off_and_draining(sm)
    for _ in range(2):
        own = OwnUpload(sm)
        own.publish(own.generation(state="current"))
    real = drain_module.drain
    seen: list[int] = []

    def dies_second(session: Session, name: str, *, actor_id: uuid.UUID | None, epoch: int) -> Any:
        seen.append(1)
        result = real(session, name, actor_id=actor_id, epoch=epoch, batch_size=1)
        if len(seen) == 2:
            raise RuntimeError("connection dropped")
        return result

    monkeypatch.setattr(routes, "run_drain_batch", dies_second)
    with pytest.raises(RuntimeError, match="connection dropped"):
        _drain(client)
    assert _live_publications(sm) == 1
    rows = _audit_rows(sm)
    assert len(rows) == 1
    assert rows[0]["after"]["records"] == 1
    assert rows[0]["admin_user_id"] == admin


def test_a_failed_audit_row_rolls_its_batch_back_with_it(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The last batch's record() fails: that batch's work is gone too; the first stays."""
    _off_and_draining(sm)
    for _ in range(2):
        own = OwnUpload(sm)
        own.publish(own.generation(state="current"))
    calls: list[int] = []
    _batches_of_one(monkeypatch, calls)
    real_record = admin_repo.record
    records: list[int] = []

    def fails_second(session: Session, **kwargs: Any) -> None:
        records.append(1)
        if len(records) == 2:
            raise RuntimeError("audit down")
        real_record(session, **kwargs)

    monkeypatch.setattr(routes.admin_repo, "record", fails_second)
    with pytest.raises(RuntimeError, match="audit down"):
        _drain(client)
    assert len(calls) == 2
    assert _live_publications(sm) == 1
    assert _switch_row(sm, MAIN_SWITCH)["pending_drain_epoch"] == 1
    rows = _audit_rows(sm)
    assert len(rows) == 1
    assert rows[0]["after"]["records"] == 1


def test_replaying_a_finished_drain_writes_no_audit_row(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    _set(sm, MAIN_SWITCH, enabled=False, epoch=3, pending_drain_epoch=None)
    response = _drain(client, epoch=3)
    assert response.status_code == 200, response.text
    assert (response.json()["done"], response.json()["records"]) == (True, 0)
    assert _audit_rows(sm) == []


def test_history_breaks_equal_times_by_id(sm: sessionmaker[Session], admin: uuid.UUID) -> None:
    at = datetime(2026, 12, 1, 12, tzinfo=UTC)
    ids = sorted(uuid.uuid4() for _ in range(3))
    with sm.begin() as session:
        for row_id in ids:  # ascending, so heap order is the opposite of the expected one
            session.execute(
                sa.insert(admin_repo.admin_audit_log).values(
                    id=row_id,
                    admin_user_id=admin,
                    action="switch_on",
                    target_kind=admin_repo.TARGET_KIND,
                    target_id=admin_repo.switch_target_id(MAIN_SWITCH),
                    reason="same instant",
                    before=None,
                    after=None,
                    created_at=at,
                )
            )
    with sm() as session:
        whole, _ = admin_repo.history_page(session, after=None)
        page, key = admin_repo.history_page(session, after=None, limit=1)
        walked = [page[0].id]
        while key is not None:
            page, key = admin_repo.history_page(session, after=key, limit=1)
            walked.append(page[0].id)
    assert [entry.id for entry in whole] == ids[::-1]
    assert walked == ids[::-1]


def test_a_refused_batch_keeps_the_committed_ones_and_audits_them(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _off_and_draining(sm)
    for _ in range(3):
        own = OwnUpload(sm)
        own.publish(own.generation(state="current"))
    real = drain_module.drain
    seen: list[int] = []

    def blocked_third(
        session: Session, name: str, *, actor_id: uuid.UUID | None, epoch: int
    ) -> Any:
        seen.append(1)
        result = real(session, name, actor_id=actor_id, epoch=epoch, batch_size=1)
        if len(seen) == 3:
            raise drain_module.DrainBlockedError(2)
        return result

    monkeypatch.setattr(routes, "run_drain_batch", blocked_third)
    response = _drain(client)
    assert response.status_code == 409
    assert response.headers["Cache-Control"] == NO_STORE
    assert response.json()["detail"] == {"code": "drain_blocked", "blockers": 2}
    with sm() as session:
        live = session.execute(
            sa.text("SELECT count(*) FROM result_publications WHERE retired_at IS NULL")
        ).scalar_one()
    assert live == 1  # two batches committed, the third rolled back
    assert _switch_row(sm, MAIN_SWITCH)["pending_drain_epoch"] == 1
    rows = _audit_rows(sm)
    assert [(r["action"], r["after"]["records"], r["after"]["done"]) for r in rows] == [
        ("drain", 1, False),
        ("drain", 1, False),
    ]
    history = client.get(BASE).json()["history"]["rows"]
    assert len(history) == 1
    assert history[0]["after"]["records"] == 2


def test_a_drain_blocked_at_once_changes_nothing_and_writes_no_audit_row(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _off_and_draining(sm)

    def blocked(session: Session, name: str, *, actor_id: uuid.UUID | None, epoch: int) -> Any:
        raise drain_module.DrainBlockedError(3)

    monkeypatch.setattr(routes, "run_drain_batch", blocked)
    response = _drain(client)
    assert response.status_code == 409
    assert response.json()["detail"] == {"code": "drain_blocked", "blockers": 3}
    assert _audit_rows(sm) == []


def test_the_drain_stops_at_its_time_budget_and_resumes(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _off_and_draining(sm)
    for _ in range(3):
        own = OwnUpload(sm)
        own.publish(own.generation(state="current"))
    calls: list[int] = []
    _batches_of_one(monkeypatch, calls)
    monkeypatch.setattr(routes, "DRAIN_TIME_BUDGET_S", 0.0)

    first = _drain(client).json()
    assert (first["done"], first["records"], first["remaining"]) == (False, 1, 2)
    rows = _audit_rows(sm)
    assert len(rows) == 1
    assert rows[0]["after"]["done"] is False
    assert rows[0]["after"]["draining"] is True

    monkeypatch.setattr(routes, "DRAIN_TIME_BUDGET_S", 20.0)
    second = _drain(client).json()
    assert (second["done"], second["records"], second["remaining"]) == (True, 2, 0)
    assert len(_audit_rows(sm)) == 3


def test_a_stale_epoch_is_refused_and_changes_nothing(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route sends the body's epoch, not the switch's: a preview from before is refused."""
    _off_and_draining(sm, epoch=4)
    own = OwnUpload(sm)
    own.publish(own.generation(state="current"))
    real_batch = routes.run_drain_batch
    attempted = False

    def once(
        session: Session, name: str, *, actor_id: uuid.UUID, epoch: int
    ) -> drain_module.DrainResult:
        nonlocal attempted
        assert not attempted, "a stale epoch must never be retried"
        attempted = True
        return real_batch(session, name, actor_id=actor_id, epoch=epoch)

    monkeypatch.setattr(routes, "run_drain_batch", once)
    response = _drain(client, epoch=3)
    assert response.status_code == 409, response.text
    assert response.headers["Cache-Control"] == NO_STORE
    assert response.json()["detail"] == {"code": "stale_drain"}
    assert _switch_row(sm, MAIN_SWITCH)["pending_drain_epoch"] == 4
    with sm() as session:
        live = session.execute(
            sa.text("SELECT count(*) FROM result_publications WHERE retired_at IS NULL")
        ).scalar_one()
    assert live == 1
    assert _audit_rows(sm) == []


def test_a_stale_epoch_is_never_retried(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _off_and_draining(sm)
    calls: list[int] = []

    def stale(session: Session, name: str, *, actor_id: uuid.UUID | None, epoch: int) -> Any:
        calls.append(epoch)
        if len(calls) > 1:  # a retry would succeed here, so retrying cannot hide as a hang
            return drain_module.DrainResult(MAIN_SWITCH, epoch, True, 0, 0, 0, 0, 0, 0, 0, 0)
        raise drain_module.MissingPagesError("stale_drain")

    monkeypatch.setattr(routes, "run_drain_batch", stale)
    response = _drain(client, epoch=1)
    assert response.status_code == 409
    assert response.json()["detail"] == {"code": "stale_drain"}
    assert calls == [1]


def test_the_drain_never_runs_in_the_previews_transaction(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The preview holds the switch rows FOR SHARE; a batch in that transaction would upgrade."""
    _off_and_draining(sm)
    for _ in range(2):
        own = OwnUpload(sm)
        own.publish(own.generation(state="current"))
    real_preview = drain_module.preview_drain
    previews: list[int] = []

    def preview(session: Session, name: str, *, epoch: int | None = None) -> Any:
        previews.append(int(session.execute(sa.text("SELECT txid_current()")).scalar_one()))
        return real_preview(session, name, epoch=epoch)

    monkeypatch.setattr(routes.missing_pages_drain, "preview_drain", preview)
    batches: list[int] = []
    _batches_of_one(monkeypatch, batches)

    epoch = client.get(f"{BASE}/switches/{MAIN_SWITCH}/drain-preview").json()["epoch"]
    assert len(previews) == 1
    body = _drain(client, epoch=epoch).json()
    assert body["done"] is True
    assert len(previews) == 1  # the drain route does not preview
    assert len(batches) == 2
    assert not set(batches) & set(previews)


def test_a_finished_drain_previews_as_not_pending(
    sm: sessionmaker[Session], client: TestClient, admin: uuid.UUID
) -> None:
    _set(sm, MAIN_SWITCH, enabled=False, epoch=3, pending_drain_epoch=None)
    body = client.get(f"{BASE}/switches/{MAIN_SWITCH}/drain-preview").json()
    assert (body["epoch"], body["pending"], body["records"]) == (3, False, 0)


@pytest.mark.parametrize(
    ("method", "suffix", "body", "target"),
    [
        ("POST", "/drain", {"reason": REASON, "epoch": 1}, "run_drain_batch"),
        ("POST", "", {"enabled": False, "reason": REASON}, "switch_off"),
        ("GET", "/drain-preview", None, "preview_drain"),
    ],
)
def test_a_lock_order_failure_answers_busy_retry(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    suffix: str,
    body: object,
    target: str,
) -> None:
    """S3's ``LockOrderError`` (503 ``try_again``) reaches the client as ``busy_retry``."""
    from lemely.db.missing_pages_lifecycle import LockOrderError

    _off_and_draining(sm)
    if target == "switch_off":
        _set(sm, MAIN_SWITCH, enabled=True, pending_drain_epoch=None)

    def give_up(*_: object, **__: object) -> Any:
        raise LockOrderError

    owner = routes.missing_pages_drain if target == "preview_drain" else routes
    monkeypatch.setattr(owner, target, give_up)
    response = client.request(method, f"{BASE}/switches/{MAIN_SWITCH}{suffix}", json=body)
    assert response.status_code == 503, response.text
    assert response.json()["detail"] == {"code": "busy_retry"}
    assert response.headers["Retry-After"] == "2"
    assert response.headers["Cache-Control"] == NO_STORE
    assert _audit_rows(sm) == []


def test_the_real_adapter_uses_the_batch_size(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def fake(
        session: object, name: str, *, actor_id: object, epoch: int, batch_size: int | None
    ) -> str:
        seen.update(name=name, actor_id=actor_id, epoch=epoch, batch_size=batch_size)
        return "result"

    monkeypatch.setattr(routes.missing_pages_drain, "drain", fake)
    actor = uuid.uuid4()
    session: Any = object()
    assert routes.run_drain_batch(session, MAIN_SWITCH, actor_id=actor, epoch=7) == "result"
    assert seen == {
        "name": MAIN_SWITCH,
        "actor_id": actor,
        "epoch": 7,
        "batch_size": routes.DRAIN_BATCH_SIZE,
    }
    assert 1 <= routes.DRAIN_BATCH_SIZE <= 500


# --- lock timeout ------------------------------------------------------------------------------


@contextmanager
def _switch_lock_held(sm: sessionmaker[Session]) -> Iterator[None]:
    """Hold both switch rows FOR UPDATE in another transaction while the body runs."""
    holder = sm()
    try:
        holder.execute(sa.text("SELECT name FROM feature_switches FOR UPDATE"))
        yield
    finally:
        holder.rollback()
        holder.close()


@pytest.mark.parametrize(
    ("method", "suffix", "body"),
    [
        ("POST", "/drain", {"reason": REASON, "epoch": 1}),
        ("POST", "", {"enabled": True, "reason": REASON}),
        ("GET", "/drain-preview", None),
    ],
)
def test_a_held_switch_lock_answers_busy_retry_not_a_hang(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    suffix: str,
    body: object,
) -> None:
    _off_and_draining(sm)
    if suffix == "":
        _set(sm, MAIN_SWITCH, pending_drain_epoch=None)
    monkeypatch.setattr(routes, "LOCK_TIMEOUT", "200ms")
    result: dict[str, Any] = {}

    def call() -> None:
        result["response"] = client.request(
            method, f"{BASE}/switches/{MAIN_SWITCH}{suffix}", json=body
        )

    with _switch_lock_held(sm):
        worker = threading.Thread(target=call)
        started = datetime.now(UTC)
        worker.start()
        worker.join(timeout=10)
        assert not worker.is_alive(), "the route hung on the held lock"
    assert datetime.now(UTC) - started < timedelta(seconds=5)
    response = result["response"]
    assert response.status_code == 503, response.text
    assert response.json()["detail"]["code"] == "busy_retry"
    assert response.headers["Cache-Control"] == NO_STORE
    assert _audit_rows(sm) == []


def _raise_sqlstate(session: Session, sqlstate: str) -> None:
    """A real server error with ``sqlstate``, as psycopg and SQLAlchemy deliver it."""
    session.execute(
        sa.text(f"DO $$ BEGIN RAISE EXCEPTION 'injected' USING ERRCODE = '{sqlstate}'; END $$")
    )


@pytest.mark.parametrize("sqlstate", ["40P01", "40001"])
@pytest.mark.parametrize(
    ("method", "suffix", "body", "target"),
    [
        ("POST", "/drain", {"reason": REASON, "epoch": 1}, "run_drain_batch"),
        ("POST", "", {"enabled": False, "reason": REASON}, "switch_off"),
        ("GET", "/drain-preview", None, "preview_drain"),
    ],
)
def test_a_deadlock_or_serialization_failure_answers_busy_retry(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    sqlstate: str,
    method: str,
    suffix: str,
    body: object,
    target: str,
) -> None:
    _off_and_draining(sm)
    if target == "switch_off":
        _set(sm, MAIN_SWITCH, enabled=True, pending_drain_epoch=None)

    def fail(session: Session, *_: object, **__: object) -> Any:
        _raise_sqlstate(session, sqlstate)

    owner = routes.missing_pages_drain if target == "preview_drain" else routes
    monkeypatch.setattr(owner, target, fail)
    response = client.request(method, f"{BASE}/switches/{MAIN_SWITCH}{suffix}", json=body)
    assert response.status_code == 503, response.text
    assert response.json()["detail"] == {"code": "busy_retry"}
    assert response.headers["Retry-After"] == "2"
    assert _audit_rows(sm) == []


def test_a_batch_over_its_statement_timeout_answers_busy_retry(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``SET LOCAL statement_timeout`` per batch: a slow batch is cancelled (57014)."""
    _off_and_draining(sm)
    monkeypatch.setattr(routes, "STATEMENT_TIMEOUT", "200ms")

    def slow(session: Session, *_: object, **__: object) -> Any:
        session.execute(sa.text("SELECT pg_sleep(5)"))

    monkeypatch.setattr(routes, "run_drain_batch", slow)
    started = datetime.now(UTC)
    response = _drain(client)
    assert datetime.now(UTC) - started < timedelta(seconds=3)
    assert response.status_code == 503, response.text
    assert response.json()["detail"] == {"code": "busy_retry"}
    assert _audit_rows(sm) == []


def test_a_preview_over_its_statement_timeout_answers_busy_retry(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The preview's read is bounded like a batch: a slow one is cancelled (57014)."""
    _off_and_draining(sm)
    monkeypatch.setattr(routes, "STATEMENT_TIMEOUT", "200ms")

    def slow(session: Session, *_: object, **__: object) -> Any:
        session.execute(sa.text("SELECT pg_sleep(5)"))

    monkeypatch.setattr(routes.missing_pages_drain, "preview_drain", slow)
    started = datetime.now(UTC)
    response = client.get(f"{BASE}/switches/{MAIN_SWITCH}/drain-preview")
    assert datetime.now(UTC) - started < timedelta(seconds=3)
    assert response.status_code == 503, response.text
    assert response.json()["detail"] == {"code": "busy_retry"}
    assert response.headers["Retry-After"] == "2"
    assert response.headers["Cache-Control"] == NO_STORE


def test_the_drain_timeout_is_set_for_each_batch_only(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _off_and_draining(sm)
    seen: list[str] = []

    def note(session: Session, name: str, *, actor_id: uuid.UUID | None, epoch: int) -> Any:
        seen.append(session.execute(sa.text("SHOW statement_timeout")).scalar_one())
        return drain_module.DrainResult(MAIN_SWITCH, epoch, True, 0, 0, 0, 0, 0, 0, 0, 0)

    monkeypatch.setattr(routes, "run_drain_batch", note)
    assert _drain(client).status_code == 200
    assert seen == ["10s"]
    with sm() as session:  # SET LOCAL: the pooled connection is back to the default
        assert session.execute(sa.text("SHOW statement_timeout")).scalar_one() == "0"


def test_a_stopped_drain_logs_the_error_type_and_sqlstate_only(
    sm: sessionmaker[Session],
    client: TestClient,
    admin: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No SQL text and no bound parameters reach the log (they can carry user ids)."""
    from structlog.testing import capture_logs

    _off_and_draining(sm)
    for _ in range(2):
        own = OwnUpload(sm)
        own.publish(own.generation(state="current"))
    real = drain_module.drain
    seen: list[int] = []

    def deadlock_second(
        session: Session, name: str, *, actor_id: uuid.UUID | None, epoch: int
    ) -> Any:
        seen.append(1)
        if len(seen) == 2:
            raise OperationalError(
                "SELECT :secret",
                {"secret": "bound-param-secret"},
                DeadlockDetected("injected"),
            )
        return real(session, name, actor_id=actor_id, epoch=epoch, batch_size=1)

    monkeypatch.setattr(routes, "run_drain_batch", deadlock_second)
    with capture_logs() as logs:
        response = _drain(client)
    assert response.status_code == 503
    assert [r["after"]["records"] for r in _audit_rows(sm)] == [1]  # batch 1 kept, audited
    stops = [e for e in logs if e["event"] == "missing_pages.drain_stopped"]
    assert len(stops) == 1
    entry = stops[0]
    assert entry["error"] == "OperationalError"
    assert entry["sqlstate"] == "40P01"
    assert entry["batches"] == 1
    assert set(entry) <= {"event", "log_level", "switch", "batches", "records", "error", "sqlstate"}
    for text in ("injected", "RAISE", "SELECT", "bound-param-secret"):
        assert text not in repr(logs)


# --- purge -------------------------------------------------------------------------------------


def test_purging_an_admin_or_a_user_works_with_switch_audit_rows(
    sm: sessionmaker[Session], client: TestClient
) -> None:
    """The purge deletes a doomed admin's rows (actor, RESTRICT) and clears ``changed_by``.

    ``feature_switch`` targets name no user row, so a kept admin's history stays whole.
    """
    doomed = _add_user(sm, Role.platform_admin, email="gone-admin@example.com")
    kept = _add_user(sm, Role.platform_admin, email="keeper@lemelyig.com")
    student = _add_user(sm, Role.student, email="kid@example.com")
    act_as(client, doomed, Role.platform_admin)
    assert _post_switch(client, MAIN_SWITCH, True).status_code == 200
    act_as(client, kept, Role.platform_admin)
    assert _post_switch(client, MCQ_SWITCH, True).status_code == 200
    act_as(client, doomed, Role.platform_admin)
    assert _post_switch(client, MAIN_SWITCH, False).status_code == 200
    assert len(_audit_rows(sm)) == 3

    engine = sm.kw["bind"]
    with engine.begin() as conn:
        plan = plan_purge(conn, ("lemelyig.com",))
        assert plan.deleted_rows["admin_audit_log"] == 2
        execute_purge(conn, plan)

    rows = _audit_rows(sm)
    assert [(r["admin_user_id"], r["action"]) for r in rows] == [(kept, "switch_on")]
    assert _switch_row(sm, MAIN_SWITCH)["changed_by"] is None
    assert _switch_row(sm, MAIN_SWITCH)["pending_drain_epoch"] == 1
    assert _switch_row(sm, MCQ_SWITCH)["changed_by"] == kept
    with sm() as session:
        assert (
            session.execute(
                sa.text("SELECT count(*) FROM users WHERE id = :s"), {"s": student}
            ).scalar_one()
            == 0
        )

    act_as(client, kept, Role.platform_admin)
    body = client.get(BASE).json()
    assert body["switches"][0]["changedBy"] is None
    assert [r["admin"]["id"] for r in body["history"]["rows"]] == [str(kept)]
