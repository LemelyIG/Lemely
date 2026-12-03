"""A login never writes ``users.role`` over a change committed while it was running.

Real ``AuthService.login`` and real ``DbUserMirror`` on a throwaway Postgres. The competing change
is committed from another connection between login's first look at ``users`` and its write,
whichever statements those are.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.auth.gotrue import GoTrueToken
from lemely.auth.mirror import DbUserMirror
from lemely.auth.service import AuthResult, AuthService, DeviceContext
from lemely.auth.tokens import decode_token, mint_refresh_token
from lemely.db import models
from lemely.db.base import Base
from lemely.db.device_repo import (
    AdminRegistrationRejectedError,
    DeviceRegistration,
    DeviceRegistry,
)
from lemely.db.models import User
from lemely.db.models.enums import Role
from lemely.db.session import get_engine
from lemely.runtime.config import Settings
from lemely.runtime.errors import AuthError
from tests.auth_fakes import FakeGoTrueBackend, FakeUserMirror

models.import_all_models()

EMAIL = "owner@lemelyig.com"
PASSWORD = "pw-for-this-test"
VERIFIED = datetime(2026, 1, 1, tzinfo=UTC)


class _Stack:
    def __init__(self, settings: Settings, engine: Engine) -> None:
        self.settings = settings
        self.factory: sessionmaker[Session] = sessionmaker(engine, expire_on_commit=False)
        self.gotrue = FakeGoTrueBackend()
        self.devices = DeviceRegistry(self.factory)
        self.uid = self.gotrue.admin_create_user(EMAIL, PASSWORD, "student").id

    def seed(self, role: Role, email: str = EMAIL) -> None:
        with self.factory.begin() as session:
            session.add(
                User(id=self.uid, email=email, role=role, email_verified_at=VERIFIED, phone="+201")
            )

    def set_role(self, role: Role) -> None:
        with self.factory.begin() as session:
            session.execute(sa.update(User).where(User.id == self.uid).values(role=role))

    def promote(self) -> None:
        # Same lock and ordering as the grant script.
        with self.factory.begin() as session:
            user = session.get_one(User, self.uid, with_for_update=True)
            for device in self.devices.active_devices(self.uid):
                self.devices.revoke(self.uid, device.device_id)
            user.role = Role.platform_admin

    def row(self) -> User:
        with self.factory() as session:
            return session.get_one(User, self.uid)

    def service(self) -> AuthService:
        return AuthService(
            gotrue=self.gotrue,
            mirror=DbUserMirror(self.settings),
            sms=None,  # type: ignore[arg-type]
            otp_store=None,  # type: ignore[arg-type]
            settings=self.settings,
            device_registry=self.devices,
        )

    def login(self, **kwargs: Any) -> AuthResult:
        return self.service().login(EMAIL, PASSWORD, **kwargs)

    def token_role(self, result: AuthResult) -> str:
        assert result.role.value == decode_token(result.access_token, self.settings).app_role
        return result.role.value


@pytest.fixture
def stack() -> Iterator[_Stack]:
    base = make_url(Settings().database.url)
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect():
            pass
    except OperationalError:
        admin.dispose()
        pytest.skip("local Postgres not reachable")
    name = f"lemely_test_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    url = base.set(database=name).render_as_string(hide_password=False)
    engine = create_engine(url)
    # Copied, not validated: LEMELY_DATABASE__URL would win over a constructor value.
    settings = Settings()
    settings = settings.model_copy(
        update={"database": settings.database.model_copy(update={"url": url})}
    )
    try:
        Base.metadata.create_all(engine)
        yield _Stack(settings, engine)
    finally:
        engine.dispose()
        # DbUserMirror re-points the process-wide engine at this database; point it back.
        get_engine(Settings())
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def _change_during_login(
    stack: _Stack, change: Callable[[], None], *, before_insert: bool = False
) -> list[str]:
    """Commit the change between the old read and write, or before the new locking read."""
    fired: list[str] = []

    def fire(point: str) -> None:
        if not fired:
            fired.append(point)
            change()

    def before_execute(*args: Any) -> None:
        statement = args[2]
        if before_insert and statement.startswith("INSERT INTO users "):
            fire("before insert")
        if (
            not before_insert
            and statement.startswith("SELECT users.")
            and "FOR UPDATE" in statement
        ):
            fire("before locking read")

    def after_execute(*args: Any) -> None:
        if not before_insert and args[2].startswith("SELECT users."):
            fire("after read")

    engine = get_engine(stack.settings)
    event.listen(engine, "before_cursor_execute", before_execute)
    event.listen(engine, "after_cursor_execute", after_execute)
    return fired


@pytest.mark.parametrize("stored_email", [EMAIL, "previous@lemelyig.com"])
@pytest.mark.parametrize(
    ("before", "after"),
    [
        (Role.student, Role.teacher),
        (Role.platform_admin, Role.student),
        (Role.platform_admin, Role.teacher),
    ],
)
def test_a_role_change_during_login_survives_and_is_minted(
    stack: _Stack, before: Role, after: Role, stored_email: str
) -> None:
    stack.seed(before, stored_email)
    fired = _change_during_login(stack, lambda: stack.set_role(after))

    result = stack.login()

    assert fired
    assert stack.row().role is after
    assert stack.row().email == EMAIL
    assert stack.token_role(result) == after.value


def test_a_row_mirrored_during_a_first_login_keeps_its_role(stack: _Stack) -> None:
    fired = _change_during_login(stack, lambda: stack.seed(Role.teacher), before_insert=True)

    result = stack.login()

    assert fired
    assert stack.row().role is Role.teacher
    assert stack.row().phone == "+201"
    assert stack.token_role(result) == "teacher"


def test_a_demotion_while_the_device_registers_is_what_the_token_carries(
    stack: _Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once the session exists it can be revoked; before that, only this read can notice."""
    stack.seed(Role.platform_admin)
    register = stack.devices.register_login

    def demote_then_register(*args: Any, **kwargs: Any) -> Any:
        stack.set_role(Role.student)
        return register(*args, **kwargs)

    monkeypatch.setattr(stack.devices, "register_login", demote_then_register)

    result = stack.login(device=DeviceContext(client_device_id="d1"))

    assert stack.token_role(result) == "student"


def test_a_never_mirrored_user_is_inserted_as_a_student(stack: _Stack) -> None:
    result = stack.login()

    row = stack.row()
    assert (row.role, row.email, row.email_verified_at) == (Role.student, EMAIL, None)
    assert stack.token_role(result) == "student"


@pytest.mark.parametrize(
    ("stored_email", "verified_at"),
    [(EMAIL, VERIFIED), ("OWNER@lemelyig.com", VERIFIED), ("previous@lemelyig.com", None)],
)
def test_login_still_syncs_the_email_and_resets_only_a_new_address(
    stack: _Stack, stored_email: str, verified_at: datetime | None
) -> None:
    stack.seed(Role.teacher, stored_email)

    result = stack.login()

    row = stack.row()
    assert (row.email, row.email_verified_at) == (EMAIL, verified_at)
    assert row.phone == "+201"
    assert decode_token(result.access_token, stack.settings).phone == "+201"


def test_login_resets_verification_when_the_database_folds_distinct_addresses(
    stack: _Stack,
) -> None:
    # This collation lowercases dotted and ASCII I to the same character. Login must match
    # the mirror's existing Python comparison so verification attaches to the same inbox.
    with stack.factory.begin() as session:
        session.execute(
            sa.text('ALTER TABLE users ALTER COLUMN email TYPE varchar COLLATE "C.utf8"')
        )
    stack.seed(Role.student, "owner@lemelyİg.com")

    stack.login()

    assert stack.row().email_verified_at is None


def test_login_still_fails_when_the_address_belongs_to_another_row(stack: _Stack) -> None:
    with stack.factory.begin() as session:
        session.add(User(id=uuid.uuid4(), email=EMAIL, role=Role.student))
    with pytest.raises(sa.exc.IntegrityError):
        stack.login()


def test_an_account_deleted_during_login_gets_no_token(
    stack: _Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.seed(Role.platform_admin)

    def delete_then_register(*_args: Any, **_kwargs: Any) -> None:
        with stack.factory.begin() as session:
            session.execute(sa.delete(User).where(User.id == stack.uid))

    monkeypatch.setattr(stack.devices, "register_login", delete_then_register)

    with pytest.raises(AuthError):
        stack.login(device=DeviceContext(client_device_id="d1"))


@pytest.mark.parametrize("had_mirror", [False, True])
@pytest.mark.parametrize("session_bound", [False, True])
def test_admin_login_requires_password_proof_for_an_existing_admin(
    stack: _Stack, monkeypatch: pytest.MonkeyPatch, had_mirror: bool, session_bound: bool
) -> None:
    if had_mirror:
        stack.seed(Role.student)
    password_grant = stack.gotrue.password_grant

    def grant_with_role_change(email: str, password: str) -> GoTrueToken:
        result = password_grant(email, password)
        if had_mirror:
            stack.promote()
        else:
            stack.seed(Role.platform_admin)
        return result

    monkeypatch.setattr(stack.gotrue, "password_grant", grant_with_role_change)
    with pytest.raises(AuthError):
        stack.login(device=DeviceContext() if session_bound else None)

    assert stack.row().role is Role.platform_admin
    assert stack.devices.active_devices(stack.uid) == []


def test_registration_checks_admin_eligibility_at_the_device_write(
    stack: _Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.seed(Role.student)
    register = stack.devices.register_login

    def register_after_role_change(*args: Any, **kwargs: Any) -> DeviceRegistration:
        stack.promote()
        return register(*args, **kwargs)

    monkeypatch.setattr(stack.devices, "register_login", register_after_role_change)
    with pytest.raises(AuthError):
        stack.login(device=DeviceContext())

    assert stack.devices.active_devices(stack.uid) == []


def test_registration_waiting_behind_an_uncommitted_grant_sees_the_new_role(stack: _Stack) -> None:
    stack.seed(Role.student)
    waiting = sa.text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    with ThreadPoolExecutor(1) as pool:
        with stack.factory.begin() as session:
            user = session.get_one(User, stack.uid, with_for_update=True)
            registration = pool.submit(stack.devices.register_login, stack.uid)
            deadline = time.monotonic() + 10
            while True:
                # A fresh connection each time: the activity view is frozen per transaction.
                with stack.factory() as observer:
                    if observer.scalar(waiting):
                        break
                assert time.monotonic() < deadline, "registration never waited for the row lock"
                time.sleep(0.02)
            user.role = Role.platform_admin
        with pytest.raises(AdminRegistrationRejectedError):
            registration.result(timeout=10)

    assert stack.devices.active_devices(stack.uid) == []


def test_a_lost_first_insert_waits_for_a_change_to_the_winning_row(stack: _Stack) -> None:
    """The re-read is locked: otherwise the sync compares an address already replaced."""
    mirror = DbUserMirror(stack.settings)
    waiting = sa.text(
        "SELECT count(*) FROM pg_stat_activity"
        " WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    holder = stack.factory()
    held = threading.Event()

    def lose_then_hold(*args: Any) -> None:
        if args[2].startswith("INSERT INTO users ") and not held.is_set():
            holder.get_one(User, stack.uid, with_for_update=True).email = "new@lemelyig.com"
            holder.flush()
            held.set()

    fired = _change_during_login(stack, lambda: stack.seed(Role.teacher), before_insert=True)
    event.listen(get_engine(stack.settings), "after_cursor_execute", lose_then_hold)
    try:
        with ThreadPoolExecutor(1) as pool:
            sync = pool.submit(mirror.sync_login, stack.uid, EMAIL)
            deadline = time.monotonic() + 10
            while not sync.done() and time.monotonic() < deadline:
                if held.is_set():
                    with stack.factory() as observer:
                        if observer.scalar(waiting):
                            break
                time.sleep(0.02)
            holder.commit()
            sync.result(timeout=10)
    finally:
        holder.close()

    assert fired and held.is_set()
    assert (stack.row().email, stack.row().email_verified_at) == (EMAIL, None)


def test_login_uses_only_password_proof_for_the_same_admin_identity(
    stack: _Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.seed(Role.platform_admin)
    alias = "different@lemelyig.com"
    with stack.factory.begin() as session:
        session.add(User(id=uuid.uuid4(), email=alias, role=Role.platform_admin))
    grant = stack.gotrue.password_grant
    monkeypatch.setattr(stack.gotrue, "password_grant", lambda _email, pw: grant(EMAIL, pw))

    with pytest.raises(AuthError):
        stack.service().login(alias, PASSWORD, device=DeviceContext())

    assert stack.devices.active_devices(stack.uid) == []


def test_login_cannot_use_a_session_registered_just_before_the_grant(
    stack: _Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.seed(Role.student)
    register = stack.devices.register_login
    registered: list[uuid.UUID] = []

    def register_then_promote(*args: Any, **kwargs: Any) -> DeviceRegistration:
        result = register(*args, **kwargs)
        registered.append(result.session_id)
        stack.promote()
        return result

    monkeypatch.setattr(stack.devices, "register_login", register_then_promote)
    with pytest.raises(AuthError):
        stack.login(device=DeviceContext())

    assert len(registered) == 1
    assert not stack.devices.is_session_live(registered[0])


def test_admin_relogin_after_grant_has_a_live_refreshable_session(stack: _Stack) -> None:
    stack.seed(Role.student)
    ordinary = stack.login(device=DeviceContext(client_device_id="same-browser"))
    stack.promote()
    result = stack.login(device=DeviceContext(client_device_id="same-browser"))

    assert stack.token_role(result) == "platform_admin"
    assert ordinary.refresh_token is not None
    assert result.refresh_token is not None
    with pytest.raises(AuthError):
        stack.service().refresh(ordinary.refresh_token)
    assert stack.token_role(stack.service().refresh(result.refresh_token)) == "platform_admin"


def test_admin_refresh_requires_an_email_session_still_live_after_reading_the_role(
    stack: _Stack, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack.seed(Role.student)
    result = stack.login(device=DeviceContext())
    assert result.refresh_token is not None
    redeem = stack.devices.redeem_refresh_token

    def redeem_across_role_change(*args: Any, **kwargs: Any) -> uuid.UUID:
        user_id = redeem(*args, **kwargs)
        stack.promote()
        return user_id

    monkeypatch.setattr(stack.devices, "redeem_refresh_token", redeem_across_role_change)
    with pytest.raises(AuthError):
        stack.service().refresh(result.refresh_token)


def test_admin_refresh_refuses_a_session_not_opened_with_a_password(stack: _Stack) -> None:
    stack.seed(Role.platform_admin)
    device = stack.devices.register_login(stack.uid, allow_platform_admin=True)
    refresh = mint_refresh_token(
        user_id=stack.uid,
        settings=stack.settings,
        session_id=device.session_id,
        token_id=device.refresh_token_id,
        provider="phone",
    )

    with pytest.raises(AuthError):
        stack.service().refresh(refresh)


def test_the_fake_mirror_login_write_keeps_the_stored_role() -> None:
    """The in-memory mirror the auth tests run on keeps the same rule as ``DbUserMirror``."""
    mirror = FakeUserMirror()
    known, new = uuid.uuid4(), uuid.uuid4()
    mirror.upsert(known, email="old@lemelyig.com", role=Role.platform_admin)

    mirror.sync_login(known, "new@lemelyig.com")
    mirror.sync_login(new, "fresh@lemelyig.com")

    assert (mirror.rows[known].role, mirror.rows[known].email) == (
        Role.platform_admin,
        "new@lemelyig.com",
    )
    assert mirror.rows[new].role is Role.student
