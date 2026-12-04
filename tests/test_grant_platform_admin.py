"""``scripts.grant_platform_admin``: promote one existing, verified, unused account.

GoTrue is faked at ``httpx``, so the real client and the real request shapes run.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from lemely.db import models
from lemely.db.auth_token_repo import AuthTokenService, TokenAlreadyUsed
from lemely.db.base import Base
from lemely.db.device_repo import DeviceRegistry
from lemely.db.models import (
    AuthToken,
    Device,
    ParentChildLink,
    PushSubscription,
    School,
    SchoolClass,
    SchoolMembership,
    User,
)
from lemely.db.models.enums import AuthTokenPurpose, MembershipRole, Role
from lemely.db.models.ops import NotificationPreference
from lemely.db.notification_prefs_repo import DEFAULTS, NotificationPreferencesService
from lemely.runtime.config import DatabaseSettings, Settings, SupabaseSettings
from scripts import grant_platform_admin as cli

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

models.import_all_models()

EMAIL = "owner.person@lemelyig.com"
MASKED = "o***@lemelyig.com"
# Assembled, so no scanner rewrites it and leaves the leak tests vacuous.
FAKE_SECRET = "-".join(("fake", "service", "role", "value"))


def _server_reachable(url: str) -> bool:
    engine = create_engine(make_url(url).set(database="postgres"))
    try:
        with engine.connect():
            return True
    except OperationalError:
        return False
    finally:
        engine.dispose()


@pytest.fixture
def pg_sessionmaker() -> Iterator[sessionmaker[Session]]:
    """A throwaway database, dropped afterwards (mirrors the other admin suites)."""
    base_url = DatabaseSettings().url
    if not _server_reachable(base_url):
        pytest.skip("local Postgres not reachable")

    admin = create_engine(make_url(base_url).set(database="postgres"), isolation_level="AUTOCOMMIT")
    dbname = f"lemely_test_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{dbname}"'))

    engine = create_engine(make_url(base_url).set(database=dbname))
    Base.metadata.create_all(engine)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False, future=True)
    finally:
        engine.dispose()
        with admin.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{dbname}" WITH (FORCE)'))
        admin.dispose()


class _GoTrue:
    """GoTrue's admin user endpoint, with a log of what happened in which order."""

    def __init__(self) -> None:
        self.users: dict[str, dict[str, object]] = {}
        self.events: list[str] = []
        self.passwords: list[str] = []
        self.get_error: Exception | None = None
        self.missing = False
        self.put_result: int | Exception = 200
        self.on_get: Callable[[], None] = lambda: None
        self.on_put: Callable[[], None] = lambda: None

    def add(self, uid: uuid.UUID, email: str, /, **extra: object) -> None:
        confirmed = "2026-01-01T00:00:00Z"
        # What GoTrue answers for an account made by this product's signup.
        body: dict[str, object] = {
            "id": str(uid),
            "email": email,
            "email_confirmed_at": confirmed,
            "phone": "",
            "identities": [{"provider": "email"}],
        }
        self.users[str(uid)] = {**body, **extra}

    def _check(self, url: str, headers: dict[str, str]) -> str:
        base, _, uid = url.rpartition("/")
        assert base == "https://gotrue.test/auth/v1/admin/users"
        assert headers["apikey"] == FAKE_SECRET
        assert headers["Authorization"] == f"Bearer {FAKE_SECRET}"
        return uid

    def get(self, url: str, *, headers: dict[str, str], timeout: float) -> httpx.Response:
        uid = self._check(url, headers)
        self.events.append("check")
        self.on_get()
        if self.get_error is not None:
            raise self.get_error
        user = None if self.missing else self.users.get(uid)
        return httpx.Response(404 if user is None else 200, json=user or {"msg": FAKE_SECRET})

    def put(
        self, url: str, *, json: dict[str, str], headers: dict[str, str], timeout: float
    ) -> httpx.Response:
        self._check(url, headers)
        assert set(json) == {"password"}
        self.events.append("replace password")
        self.passwords.append(json["password"])
        self.on_put()
        if isinstance(self.put_result, Exception):
            raise self.put_result
        return httpx.Response(self.put_result, text=FAKE_SECRET)


@pytest.fixture
def gotrue(monkeypatch: pytest.MonkeyPatch) -> _GoTrue:
    fake = _GoTrue()
    settings = Settings(
        supabase=SupabaseSettings.model_validate(
            {"url": "https://gotrue.test", "service_role_key": FAKE_SECRET}
        )
    )
    monkeypatch.setattr(httpx, "get", fake.get)
    monkeypatch.setattr(httpx, "put", fake.put)
    monkeypatch.setattr(cli, "_load_settings", lambda: settings)
    return fake


@pytest.fixture
def run(
    pg_sessionmaker: sessionmaker[Session], gotrue: _GoTrue, monkeypatch: pytest.MonkeyPatch
) -> _Runner:
    """Run the real ``main`` against the throwaway database and the fake GoTrue.

    Every account GoTrue was not told about is mirrored there first, confirmed and active.
    """
    monkeypatch.setattr(cli, "get_sessionmaker", lambda _settings: pg_sessionmaker)

    def mirror() -> None:
        with pg_sessionmaker() as session:
            for uid, email in session.execute(sa.select(User.id, User.email)):
                if str(uid) not in gotrue.users:
                    gotrue.add(uid, email)

    def dry_run_id(email: str) -> str:
        with pg_sessionmaker() as session:
            found = session.scalar(sa.select(User.id).where(User.email == email.strip().lower()))
        return str(found or uuid.uuid4())

    return _Runner(monkeypatch, before=mirror, dry_run_id=dry_run_id)


class _Runner:
    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        before: Callable[[], None] = lambda: None,
        dry_run_id: Callable[[str], str] = lambda _email: str(uuid.uuid4()),
    ) -> None:
        self._monkeypatch = monkeypatch
        self._before = before
        self._dry_run_id = dry_run_id

    def __call__(
        self,
        email: str | None,
        *argv: str,
        expected: str | None = None,
        mode: str | None = None,
        revoke_to: str = "",
        allow_last: str = "",
    ) -> int:
        """``expected`` defaults to the id a dry run would have reported, on a real run only.

        ``mode`` unset leaves ``MODE`` out of the environment.
        """
        if expected is None:
            expected = "" if "--dry-run" in argv else self._dry_run_id(email or "")
        self._monkeypatch.setenv("EXPECTED_USER_ID", expected)
        if mode is None:
            self._monkeypatch.delenv("MODE", raising=False)
        else:
            self._monkeypatch.setenv("MODE", mode)
        self._monkeypatch.setenv("REVOKE_TO_ROLE", revoke_to)
        self._monkeypatch.setenv("ALLOW_LAST_ADMIN", allow_last)
        if email is None:
            self._monkeypatch.delenv("ADMIN_EMAIL", raising=False)
        else:
            self._monkeypatch.setenv("ADMIN_EMAIL", email)
        self._before()
        return cli.main(list(argv))


def _user(
    sm: sessionmaker[Session],
    email: str = EMAIL,
    role: Role = Role.student,
    *,
    verified: bool = True,
) -> uuid.UUID:
    uid = uuid.uuid4()
    with sm.begin() as session:
        session.add(
            User(
                id=uid,
                email=email,
                role=role,
                email_verified_at=datetime.now(UTC) if verified else None,
            )
        )
    return uid


def _device(sm: sessionmaker[Session], uid: uuid.UUID) -> uuid.UUID:
    did = uuid.uuid4()
    with sm.begin() as session:
        session.add(Device(id=did, user_id=uid, last_seen_at=datetime.now(UTC)))
    return did


def _role(sm: sessionmaker[Session], uid: uuid.UUID) -> Role:
    with sm() as session:
        return session.scalars(sa.select(User.role).where(User.id == uid)).one()


# ── Promotion ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("role", [Role.student, Role.teacher])
def test_promotes_a_fresh_self_signup_account(
    run: _Runner, pg_sessionmaker: sessionmaker[Session], role: Role
) -> None:
    uid = _user(pg_sessionmaker, role=role)
    bystander = _user(pg_sessionmaker, email="someone@lemelyig.com")
    assert run(EMAIL) == 0
    assert _role(pg_sessionmaker, uid) is Role.platform_admin
    assert _role(pg_sessionmaker, bystander) is Role.student


@pytest.mark.parametrize("typed", [f"  {EMAIL}\n", EMAIL.upper()])
def test_email_is_trimmed_and_case_insensitive(
    run: _Runner, pg_sessionmaker: sessionmaker[Session], typed: str
) -> None:
    uid = _user(pg_sessionmaker)
    assert run(typed) == 0
    assert _role(pg_sessionmaker, uid) is Role.platform_admin


def test_sql_wildcards_in_the_address_are_literal(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker, email="aXb@lemelyig.com")
    assert run("a_b@lemelyig.com") == 1
    assert _role(pg_sessionmaker, uid) is Role.student


def test_signs_out_only_the_promoted_account(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker)
    other = _user(pg_sessionmaker, email="someone@lemelyig.com")
    mine = [_device(pg_sessionmaker, uid), _device(pg_sessionmaker, uid)]
    theirs = _device(pg_sessionmaker, other)
    assert run(EMAIL) == 0
    registry = DeviceRegistry(pg_sessionmaker)
    assert not any(registry.is_session_live(d) for d in mine)
    assert registry.is_session_live(theirs)


def test_a_failed_sign_out_rolls_the_grant_back(
    run: _Runner,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    uid = _user(pg_sessionmaker)
    _device(pg_sessionmaker, uid)

    def boom(*_: object) -> bool:
        raise OperationalError("UPDATE devices", {"email": EMAIL}, Exception(FAKE_SECRET))

    monkeypatch.setattr(DeviceRegistry, "revoke", boom)
    assert run(EMAIL) == 1
    assert _role(pg_sessionmaker, uid) is Role.student
    out = capsys.readouterr()
    assert "OperationalError" in out.err
    assert "password was replaced" in out.err
    assert "dry run" in out.err
    assert EMAIL not in out.out + out.err
    assert FAKE_SECRET not in out.out + out.err


# ── Password replacement and the locked step ────────────────────────────────────────


def _locked(sm: sessionmaker[Session], uid: uuid.UUID) -> bool:
    with sm() as session:
        try:
            session.execute(sa.select(User.id).where(User.id == uid).with_for_update(nowait=True))
        except OperationalError:
            return True
        return False


def test_order_of_operations(
    run: _Runner, gotrue: _GoTrue, pg_sessionmaker: sessionmaker[Session]
) -> None:
    """Password first, and only then the lock and the grant."""
    uid = _user(pg_sessionmaker)
    seen: list[tuple[bool, Role]] = []

    def look() -> None:
        seen.append((_locked(pg_sessionmaker, uid), _role(pg_sessionmaker, uid)))

    gotrue.on_get = gotrue.on_put = look
    assert run(EMAIL) == 0
    assert gotrue.events == ["check", "replace password", "check"]
    assert [locked for locked, _ in seen] == [False, False, True]
    assert {role for _, role in seen} == {Role.student}
    assert _role(pg_sessionmaker, uid) is Role.platform_admin


def test_the_new_password_is_random_and_never_printed(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capfd: pytest.CaptureFixture[str],
) -> None:
    for email in (EMAIL, "someone@lemelyig.com"):
        _user(pg_sessionmaker, email=email)
        assert run(email) == 0
    first, second = gotrue.passwords
    assert first != second
    # 32 random bytes; under 72 characters, past which bcrypt would refuse or truncate.
    assert all(43 <= len(p) < 72 for p in gotrue.passwords)
    out = capfd.readouterr()
    assert not any(p in out.out + out.err for p in gotrue.passwords)


@pytest.mark.parametrize("result", [500, httpx.ConnectError(FAKE_SECRET)])
def test_grants_nothing_when_the_password_cannot_be_replaced(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    result: int | Exception,
) -> None:
    uid = _user(pg_sessionmaker)
    device = _device(pg_sessionmaker, uid)
    gotrue.put_result = result
    assert run(EMAIL) == 1
    assert gotrue.events == ["check", "replace password"]
    assert _role(pg_sessionmaker, uid) is Role.student
    assert DeviceRegistry(pg_sessionmaker).is_session_live(device)
    out = capsys.readouterr()
    assert "nothing was granted" in out.err
    # A timeout can land after GoTrue applied the change: do not claim the old one still works.
    assert "may have been replaced" in out.err
    assert FAKE_SECRET not in out.out + out.err


def _unverify(session: Session, uid: uuid.UUID) -> None:
    session.execute(sa.update(User).where(User.id == uid).values(email_verified_at=None))


def _teach(session: Session, uid: uuid.UUID) -> None:
    session.add(SchoolClass(name="C", teacher_id=uid))


def _promote(session: Session, uid: uuid.UUID) -> None:
    session.execute(sa.update(User).where(User.id == uid).values(role=Role.school_admin))


def _rename(session: Session, uid: uuid.UUID) -> None:
    session.execute(sa.update(User).where(User.id == uid).values(email="x@lemelyig.com"))


def _replace_account(session: Session, uid: uuid.UUID) -> None:
    _rename(session, uid)
    session.add(
        User(id=uuid.uuid4(), email=EMAIL, role=Role.student, email_verified_at=datetime.now(UTC))
    )


@pytest.mark.parametrize("change", [_unverify, _teach, _promote, _rename, _replace_account])
def test_refuses_when_the_account_changed_after_the_password_was_replaced(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    change: Callable[[Session, uuid.UUID], None],
) -> None:
    uid = _user(pg_sessionmaker)
    device = _device(pg_sessionmaker, uid)

    def change_it() -> None:
        with pg_sessionmaker.begin() as session:
            change(session, uid)

    gotrue.on_put = change_it
    assert run(EMAIL) == 1
    with pg_sessionmaker() as session:
        assert Role.platform_admin not in set(session.scalars(sa.select(User.role)))
    assert DeviceRegistry(pg_sessionmaker).is_session_live(device)
    err = capsys.readouterr().err
    assert "No role changed" in err
    assert "password was replaced" in err
    assert "Forgot password" in err


def test_refuses_when_gotrue_bans_the_account_after_the_password_was_replaced(
    run: _Runner, gotrue: _GoTrue, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker)
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    gotrue.on_put = lambda: gotrue.add(uid, EMAIL, banned_until=future)
    assert run(EMAIL) == 1
    assert _role(pg_sessionmaker, uid) is Role.student


def test_refuses_when_someone_else_granted_it_after_the_password_was_replaced(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    uid = _user(pg_sessionmaker)

    def change_it() -> None:
        with pg_sessionmaker.begin() as session:
            session.execute(sa.update(User).where(User.id == uid).values(role=Role.platform_admin))

    gotrue.on_put = change_it
    assert run(EMAIL) == 1
    assert "password was replaced" in capsys.readouterr().err


def test_a_login_that_finishes_after_the_password_was_replaced_is_signed_out(
    run: _Runner, gotrue: _GoTrue, pg_sessionmaker: sessionmaker[Session]
) -> None:
    """The pre-hijack case: the old password was verified, the session registered late."""
    uid = _user(pg_sessionmaker)
    late: list[uuid.UUID] = []
    gotrue.on_put = lambda: late.append(_device(pg_sessionmaker, uid))
    assert run(EMAIL) == 0
    assert not DeviceRegistry(pg_sessionmaker).is_session_live(late[0])


def test_revokes_only_this_accounts_outstanding_tokens(
    run: _Runner, gotrue: _GoTrue, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker)
    other = _user(pg_sessionmaker, email="someone@lemelyig.com")
    tokens = AuthTokenService(pg_sessionmaker)
    purposes = (AuthTokenPurpose.password_reset, AuthTokenPurpose.email_verification)
    tokens.mint(uid, purposes[0])
    tokens.mint(other, purposes[0])
    # One more minted late.
    gotrue.on_put = lambda: tokens.mint(uid, purposes[1]) and None
    assert run(EMAIL) == 0
    with pg_sessionmaker() as session:
        rows = session.execute(sa.select(AuthToken.user_id, AuthToken.used_at)).all()
    assert len(rows) == 3
    assert all((used is None) is (owner == other) for owner, used in rows)


# ── Password resets in flight ─────────────────────────────────────────────────

RESET = AuthTokenPurpose.password_reset


def _redeemed(sm: sessionmaker[Session], uid: uuid.UUID, ago: timedelta) -> None:
    tokens = AuthTokenService(sm, clock=lambda: datetime.now(UTC) - ago)
    tokens.redeem(tokens.mint(uid, RESET), RESET)


def _unused_tokens(sm: sessionmaker[Session], uid: uuid.UUID) -> int:
    with sm() as session:
        return len(
            session.scalars(
                sa.select(AuthToken.id).where(AuthToken.user_id == uid, AuthToken.used_at.is_(None))
            ).all()
        )


def test_a_reset_redeemed_after_the_password_was_replaced_refuses(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``reset_password`` redeems first and writes GoTrue later: that write may still be coming."""
    uid = _user(pg_sessionmaker)
    device = _device(pg_sessionmaker, uid)
    AuthTokenService(pg_sessionmaker).mint(uid, RESET)
    gotrue.on_put = lambda: _redeemed(pg_sessionmaker, uid, timedelta(0))
    assert run(EMAIL) == 1
    assert _role(pg_sessionmaker, uid) is Role.student
    assert DeviceRegistry(pg_sessionmaker).is_session_live(device)
    assert _unused_tokens(pg_sessionmaker, uid) == 1
    err = capsys.readouterr().err
    assert "wait 15 minutes and rerun" in err.lower()
    assert "restarts" in err
    assert "only through" in err
    assert "Forgot password" in err

    # Fifteen minutes later the same run goes through, whatever this one stamped.
    with pg_sessionmaker.begin() as session:
        session.execute(
            sa.update(AuthToken)
            .where(AuthToken.used_at.is_not(None))
            .values(used_at=AuthToken.used_at - timedelta(minutes=15, seconds=1))
        )
    gotrue.on_put = lambda: None
    assert run(EMAIL) == 0
    assert _unused_tokens(pg_sessionmaker, uid) == 0


@pytest.mark.parametrize("flags", [(), ("--dry-run",)])
@pytest.mark.parametrize(("minutes", "code"), [(0, 1), (14, 1), (16, 0)])
def test_a_recent_reset_is_refused_before_the_password_is_replaced(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    flags: tuple[str, ...],
    minutes: int,
    code: int,
) -> None:
    uid = _user(pg_sessionmaker)
    _redeemed(pg_sessionmaker, uid, timedelta(minutes=minutes))
    assert run(EMAIL, *flags) == code
    if code:
        assert gotrue.passwords == []


def test_only_this_accounts_resets_count(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker)
    other = _user(pg_sessionmaker, email="someone@lemelyig.com")
    _redeemed(pg_sessionmaker, other, timedelta(0))
    tokens = AuthTokenService(pg_sessionmaker)
    purpose = AuthTokenPurpose.email_verification
    tokens.redeem(tokens.mint(uid, purpose), purpose)
    assert run(EMAIL) == 0


def test_a_reset_redeemed_but_not_committed_is_waited_for_and_seen(
    run: _Runner, gotrue: _GoTrue, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker)
    AuthTokenService(pg_sessionmaker).mint(uid, RESET)
    results: list[int] = []
    locked = threading.Event()
    gotrue.on_get = lambda: locked.set() if gotrue.passwords else None
    worker = threading.Thread(target=lambda: results.append(run(EMAIL)))
    with pg_sessionmaker.begin() as redeeming:
        row = redeeming.scalars(sa.select(AuthToken).with_for_update()).one()
        row.used_at = datetime.now(UTC)
        redeeming.flush()
        worker.start()
        assert locked.wait(10)
        worker.join(1.0)
        assert worker.is_alive()
    worker.join(10)
    assert results == [1]
    assert _role(pg_sessionmaker, uid) is Role.student


def test_under_the_lock_a_redeem_loses_and_nothing_new_can_be_minted(
    run: _Runner, pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = _user(pg_sessionmaker)
    tokens = AuthTokenService(pg_sessionmaker)
    link = tokens.mint(uid, RESET)
    outcome: list[str] = []
    alive: list[bool] = []

    def redeem() -> None:
        try:
            tokens.redeem(link, RESET)
            outcome.append("redeemed")
        except TokenAlreadyUsed:
            outcome.append("lost")

    workers = [
        threading.Thread(target=redeem),
        threading.Thread(target=lambda: tokens.mint(uid, RESET)),
    ]
    real = DeviceRegistry.active_devices

    def meanwhile(registry: DeviceRegistry, user_id: uuid.UUID) -> object:
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(0.7)
        alive.extend(worker.is_alive() for worker in workers)
        return real(registry, user_id)

    monkeypatch.setattr(DeviceRegistry, "active_devices", meanwhile)
    assert run(EMAIL) == 0
    for worker in workers:
        worker.join(10)
    assert alive == [True, True]
    assert outcome == ["lost"]
    # The mint waited for the grant: it is the owner's way in, not a leftover.
    assert _unused_tokens(pg_sessionmaker, uid) == 1
    assert _role(pg_sessionmaker, uid) is Role.platform_admin


def test_a_failed_runs_own_stamps_do_not_block_the_rerun(
    run: _Runner, pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = _user(pg_sessionmaker)
    _device(pg_sessionmaker, uid)
    AuthTokenService(pg_sessionmaker).mint(uid, RESET)

    def boom(*_: object) -> bool:
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(DeviceRegistry, "revoke", boom)
        assert run(EMAIL) == 1
    assert _unused_tokens(pg_sessionmaker, uid) == 1
    assert run(EMAIL) == 0
    assert _role(pg_sessionmaker, uid) is Role.platform_admin


# ── Push ──────────────────────────────────────────────────────────────────────


def _subscribe(sm: sessionmaker[Session], uid: uuid.UUID) -> None:
    with sm.begin() as session:
        session.add(
            PushSubscription(user_id=uid, endpoint=f"https://push.test/{uid}", p256dh="k", auth="a")
        )


def _subscribers(sm: sessionmaker[Session]) -> set[uuid.UUID]:
    with sm() as session:
        return set(session.scalars(sa.select(PushSubscription.user_id)))


def test_removes_only_this_accounts_push_subscriptions(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker)
    other = _user(pg_sessionmaker, email="someone@lemelyig.com")
    _subscribe(pg_sessionmaker, uid)
    _subscribe(pg_sessionmaker, other)
    assert run(EMAIL, "--dry-run") == 0
    assert _subscribers(pg_sessionmaker) == {uid, other}
    assert run(EMAIL) == 0
    assert _subscribers(pg_sessionmaker) == {other}


def test_push_subscriptions_survive_a_rolled_back_grant(
    run: _Runner, pg_sessionmaker: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    uid = _user(pg_sessionmaker)
    _device(pg_sessionmaker, uid)
    _subscribe(pg_sessionmaker, uid)

    def boom(*_: object) -> bool:
        raise RuntimeError

    monkeypatch.setattr(DeviceRegistry, "revoke", boom)
    assert run(EMAIL) == 1
    assert _subscribers(pg_sessionmaker) == {uid}


# ── Notification preferences ─────────────────────────────────────────────────


def _mute(sm: sessionmaker[Session], uid: uuid.UUID) -> None:
    with sm.begin() as session:
        session.add(NotificationPreference(user_id=uid, announcement=False, at_risk_alert=False))


def _muted(sm: sessionmaker[Session]) -> set[uuid.UUID]:
    with sm() as session:
        return set(session.scalars(sa.select(NotificationPreference.user_id)))


def test_a_grant_resets_only_this_accounts_notification_preferences(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    """Settings left by whoever registered the account must not hide mail from the new admin."""
    uid = _user(pg_sessionmaker)
    other = _user(pg_sessionmaker, email="someone@lemelyig.com")
    _mute(pg_sessionmaker, uid)
    _mute(pg_sessionmaker, other)
    assert run(EMAIL, "--dry-run") == 0
    assert _muted(pg_sessionmaker) == {uid, other}
    assert run(EMAIL) == 0
    assert _muted(pg_sessionmaker) == {other}
    assert NotificationPreferencesService(pg_sessionmaker).get(uid) == DEFAULTS


def test_a_revoke_leaves_notification_preferences_alone(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker, role=Role.platform_admin)
    _user(pg_sessionmaker, "second.admin@lemelyig.com", Role.platform_admin)
    _mute(pg_sessionmaker, uid)
    assert run(EMAIL, mode="revoke", revoke_to="student") == 0
    assert _muted(pg_sessionmaker) == {uid}


# ── The approved account ──────────────────────────────────────────────────────


@pytest.mark.parametrize("role", [Role.student, Role.platform_admin])
@pytest.mark.parametrize("flags", [(), ("--dry-run",)])
def test_refuses_an_account_other_than_the_expected_one(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
    role: Role,
) -> None:
    uid = _user(pg_sessionmaker, role=role)
    assert run(EMAIL, *flags, expected=str(uuid.uuid4())) == 1
    assert "expected" in capsys.readouterr().err
    assert gotrue.events == []
    assert _role(pg_sessionmaker, uid) is role


@pytest.mark.parametrize(
    "shape", ["", " ", "{%s}", "urn:uuid:%s", " %s", "%s\n", "hex", "not-a-uuid", "%s,%s"]
)
def test_a_real_run_needs_a_strict_user_id(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    shape: str,
) -> None:
    uid = _user(pg_sessionmaker)
    monkeypatch.setattr(cli, "get_sessionmaker", lambda _settings: pytest.fail("opened the db"))
    value = uid.hex if shape == "hex" else shape.replace("%s", str(uid))
    assert run(EMAIL, expected=value) == 1
    assert "EXPECTED_USER_ID" in capsys.readouterr().err
    assert gotrue.events == []


def test_a_real_run_needs_the_user_id_to_be_set(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("ADMIN_EMAIL", EMAIL)
    monkeypatch.delenv("EXPECTED_USER_ID", raising=False)
    monkeypatch.setattr(cli, "get_sessionmaker", lambda _settings: pytest.fail("opened the db"))
    assert cli.main([]) == 1
    assert "EXPECTED_USER_ID" in capsys.readouterr().err


def test_the_expected_id_is_case_insensitive(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker)
    assert run(EMAIL, expected=str(uid).upper()) == 0


# ── GoTrue's side of the account ──────────────────────────────────────────────


OTHER_WAYS_IN: list[tuple[dict[str, object], str]] = [
    ({"phone": "201000000000"}, "phone"),
    ({"new_phone": "201000000000"}, "new_phone"),
    ({"new_email": "other@lemelyig.com"}, "new_email"),
    ({"factors": [{"id": "x", "status": "unverified"}]}, "factors"),
    ({"identities": [{"provider": "email"}, {"provider": "google"}]}, "identity"),
    ({"identities": [{"provider": "phone"}]}, "identity"),
    ({"identities": [{}]}, "identity"),
    ({"identities": ["email"]}, "identity"),
    ({"identities": "email"}, "identity"),
    # Nothing to prove there is no other identity.
    ({"identities": None}, "identity"),
    ({"identities": []}, "identity"),
]


@pytest.mark.parametrize(("extra", "said"), OTHER_WAYS_IN)
def test_refuses_another_way_in_added_after_the_password_was_replaced(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    extra: dict[str, object],
    said: str,
) -> None:
    uid = _user(pg_sessionmaker)
    gotrue.on_put = lambda: gotrue.add(uid, EMAIL, **extra)
    assert run(EMAIL) == 1
    assert said in capsys.readouterr().err
    assert _role(pg_sessionmaker, uid) is Role.student


def test_refuses_when_gotrue_does_not_list_identities(
    run: _Runner, gotrue: _GoTrue, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker)
    gotrue.add(uid, EMAIL)
    del gotrue.users[str(uid)]["identities"]
    assert run(EMAIL, "--dry-run") == 1


@pytest.mark.parametrize("empty", ["", None, []])
def test_empty_contact_fields_are_empty(
    run: _Runner, gotrue: _GoTrue, pg_sessionmaker: sessionmaker[Session], empty: object
) -> None:
    uid = _user(pg_sessionmaker)
    gotrue.add(uid, EMAIL, phone=empty, new_phone=empty, new_email=empty, factors=empty)
    assert run(EMAIL) == 0


def test_refuses_an_account_with_a_stored_phone(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``verify_otp`` signs in whoever answers the phone stored on our own row."""
    uid = _user(pg_sessionmaker)
    with pg_sessionmaker.begin() as session:
        session.execute(sa.update(User).where(User.id == uid).values(phone="+201000000000"))
    assert run(EMAIL, "--dry-run") == 1
    assert "phone" in capsys.readouterr().err
    assert gotrue.events == []


@pytest.mark.parametrize("flags", [(), ("--dry-run",)])
@pytest.mark.parametrize(
    ("extra", "said"),
    [
        ({"banned_until": "2999-01-01T00:00:00Z"}, "banned"),
        ({"deleted_at": "2026-01-01T00:00:00Z"}, "deleted"),
        ({"email_confirmed_at": None}, "not confirmed"),
        ({"email": "other@lemelyig.com"}, "different"),
        ({"email": None}, "different"),
        ({"id": str(uuid.uuid4())}, "different"),
        *OTHER_WAYS_IN,
    ],
)
def test_refuses_an_account_gotrue_disagrees_with(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    extra: dict[str, object],
    said: str,
    flags: tuple[str, ...],
) -> None:
    uid = _user(pg_sessionmaker)
    gotrue.add(uid, EMAIL, **extra)
    assert run(EMAIL, *flags) == 1
    assert said in capsys.readouterr().err
    assert gotrue.events == ["check"]
    assert _role(pg_sessionmaker, uid) is Role.student


def test_a_ban_that_has_ended_is_not_a_ban(
    run: _Runner, gotrue: _GoTrue, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker)
    gotrue.add(uid, EMAIL, banned_until="2020-01-01T00:00:00Z")
    assert run(EMAIL) == 0


def test_refuses_an_account_gotrue_does_not_have(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    uid = _user(pg_sessionmaker)
    gotrue.missing = True
    assert run(EMAIL) == 1
    assert "sign-in account" in capsys.readouterr().err
    assert gotrue.passwords == []
    assert _role(pg_sessionmaker, uid) is Role.student


def test_a_gotrue_error_does_not_leak_its_message(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    _user(pg_sessionmaker)
    gotrue.get_error = httpx.ConnectError(f"https://{FAKE_SECRET}/{EMAIL}")
    assert run(EMAIL) == 1
    out = capsys.readouterr()
    assert "ConnectError" in out.err
    assert FAKE_SECRET not in out.out + out.err
    assert EMAIL not in out.out + out.err
    assert gotrue.passwords == []


def test_refuses_without_a_service_role_key(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _user(pg_sessionmaker)
    bare = Settings(supabase=SupabaseSettings(url="https://gotrue.test", service_role_key=None))
    monkeypatch.setattr(cli, "_load_settings", lambda: bare)
    assert run(EMAIL, "--dry-run") == 1
    assert "service-role key" in capsys.readouterr().err
    assert gotrue.events == []


def test_waits_for_a_concurrent_lock_and_sees_its_result(
    run: _Runner, gotrue: _GoTrue, pg_sessionmaker: sessionmaker[Session]
) -> None:
    """The row is locked: a change committed while we wait is the one we judge."""
    uid = _user(pg_sessionmaker)
    results: list[int] = []
    draining, held = threading.Event(), threading.Event()

    def change_it() -> None:
        draining.set()
        assert held.wait(10)

    gotrue.on_put = change_it
    worker = threading.Thread(target=lambda: results.append(run(EMAIL)))
    worker.start()
    assert draining.wait(10)
    with pg_sessionmaker.begin() as holder:
        user = holder.get(User, uid, with_for_update=True)
        assert user is not None
        user.email_verified_at = None
        holder.flush()
        held.set()
        worker.join(1.0)
        assert worker.is_alive()
    worker.join(10)
    assert results == [1]
    assert _role(pg_sessionmaker, uid) is Role.student


# ── No write ──────────────────────────────────────────────────────────────────


def test_dry_run_writes_nothing(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    uid = _user(pg_sessionmaker)
    device = _device(pg_sessionmaker, uid)
    AuthTokenService(pg_sessionmaker).mint(uid, AuthTokenPurpose.password_reset)
    assert run(EMAIL, "--dry-run") == 0
    assert _role(pg_sessionmaker, uid) is Role.student
    assert DeviceRegistry(pg_sessionmaker).is_session_live(device)
    assert gotrue.events == ["check"]
    with pg_sessionmaker() as session:
        assert session.scalars(sa.select(AuthToken.used_at)).one() is None
    out = capsys.readouterr().out
    assert "dry run" in out.lower()
    assert str(uid) in out


def test_dry_run_still_refuses(run: _Runner, pg_sessionmaker: sessionmaker[Session]) -> None:
    _user(pg_sessionmaker, verified=False)
    assert run(EMAIL, "--dry-run") == 1


def test_already_admin_is_a_no_op(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    uid = _user(pg_sessionmaker, role=Role.platform_admin)
    device = _device(pg_sessionmaker, uid)
    with pg_sessionmaker() as session:
        before = session.scalars(sa.select(User.updated_at).where(User.id == uid)).one()
    assert run(EMAIL) == 0
    with pg_sessionmaker() as session:
        assert session.scalars(sa.select(User.updated_at).where(User.id == uid)).one() == before
    assert DeviceRegistry(pg_sessionmaker).is_session_live(device)
    out = capsys.readouterr().out
    assert "already an admin" in out
    assert str(uid) in out
    assert gotrue.events == []


# ── Refusals ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "typed",
    [
        None,
        "",
        "   ",
        "not-an-email",
        "a@b",
        "a@x.com b@x.com",
        "\u212aate@lemelyig.com",  # the Kelvin sign, which lowercases to "k"
        "оwner.person@lemelyig.com",  # noqa: RUF001 - Cyrillic first letter is the point
        "x" * 250 + "@lemelyig.com",
    ],
)
def test_refuses_an_invalid_address_without_touching_the_database(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], typed: str | None
) -> None:
    def no_db() -> sessionmaker[Session]:
        raise AssertionError("database must not be opened")

    monkeypatch.setattr(cli, "get_sessionmaker", no_db)
    monkeypatch.setattr(cli, "_load_settings", no_db)
    assert _Runner(monkeypatch)(typed) == 1
    err = capsys.readouterr().err
    assert "not a valid email" in err
    if typed and typed.strip():
        assert typed not in err


def test_refuses_an_unknown_address(
    run: _Runner, pg_sessionmaker: sessionmaker[Session], capsys: pytest.CaptureFixture[str]
) -> None:
    uid = _user(pg_sessionmaker, email="someone@lemelyig.com")
    assert run(EMAIL) == 1
    assert "no account" in capsys.readouterr().err
    assert _role(pg_sessionmaker, uid) is Role.student


@pytest.mark.parametrize("stored", ["\u212aate@lemelyig.com", "Kate@lemelyig.com"])
def test_matches_the_stored_address_exactly(
    run: _Runner,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    stored: str,
) -> None:
    """Postgres ``lower()`` may fold the Kelvin sign to ``k``: never match through it."""
    lookalike = _user(pg_sessionmaker, email=stored)
    assert run("kate@lemelyig.com") == 1
    assert "no account" in capsys.readouterr().err
    assert _role(pg_sessionmaker, lookalike) is Role.student


def test_refuses_an_unverified_account(
    run: _Runner, pg_sessionmaker: sessionmaker[Session], capsys: pytest.CaptureFixture[str]
) -> None:
    uid = _user(pg_sessionmaker, verified=False)
    assert run(EMAIL) == 1
    assert "not verified" in capsys.readouterr().err
    assert _role(pg_sessionmaker, uid) is Role.student


@pytest.mark.parametrize("role", [Role.parent, Role.school_admin])
def test_refuses_roles_that_belong_to_someone_else(
    run: _Runner,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    role: Role,
) -> None:
    uid = _user(pg_sessionmaker, role=role)
    assert run(EMAIL) == 1
    assert role.value in capsys.readouterr().err
    assert _role(pg_sessionmaker, uid) is role


def test_every_role_is_decided() -> None:
    """A new role must be considered here before it can be promoted."""
    refused = {Role.parent, Role.school_admin}
    assert set(Role) == cli.PROMOTABLE_ROLES | refused | {Role.platform_admin}


@pytest.mark.parametrize("kind", ["class", "membership", "child", "school"])
def test_refuses_an_account_with_role_bound_data(
    run: _Runner,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    kind: str,
) -> None:
    uid = _user(pg_sessionmaker, role=Role.student if kind == "child" else Role.teacher)
    other = _user(pg_sessionmaker, email="parent@lemelyig.com", role=Role.parent)
    with pg_sessionmaker.begin() as session:
        school = School(name="S", created_by=uid if kind == "school" else None)
        session.add(school)
        session.flush()
        if kind == "class":
            session.add(SchoolClass(name="C", teacher_id=uid))
        elif kind == "membership":
            session.add(
                SchoolMembership(
                    school_id=school.id, user_id=uid, membership_role=MembershipRole.teacher
                )
            )
        elif kind == "child":
            session.add(ParentChildLink(parent_id=other, child_id=uid))
    table = {
        "class": "classes",
        "membership": "school_memberships",
        "child": "parent_child_links",
        "school": "schools",
    }[kind]
    before = _role(pg_sessionmaker, uid)
    assert run(EMAIL) == 1
    assert table in capsys.readouterr().err
    assert _role(pg_sessionmaker, uid) is before


@pytest.mark.parametrize("schema", ["public", "Other schema"])
def test_refuses_on_a_table_the_models_do_not_know(
    run: _Runner,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    schema: str,
) -> None:
    """Migrations create tables with no model: the database's own foreign keys decide."""
    uid = _user(pg_sessionmaker)
    other = _user(pg_sessionmaker, email="someone@lemelyig.com")
    table = f'"{schema}"."Odd ""100%%"" :name"'
    with pg_sessionmaker.begin() as session:
        conn = session.connection()
        if schema != "public":
            conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
        conn.exec_driver_sql(
            f'CREATE TABLE {table} (n int, "Owner ""%%"" :id" uuid REFERENCES public.users(id))'
        )
        conn.exec_driver_sql(f"INSERT INTO {table} VALUES (1, '{other}')")  # noqa: S608
    assert run(EMAIL, "--dry-run") == 0
    with pg_sessionmaker.begin() as session:
        session.connection().exec_driver_sql(
            f"INSERT INTO {table} VALUES (2, '{uid}')"  # noqa: S608
        )
    assert run(EMAIL) == 1
    assert 'Odd "100%" :name' in capsys.readouterr().err
    assert _role(pg_sessionmaker, uid) is Role.student


def test_refuses_on_a_foreign_key_to_another_column(
    run: _Runner, pg_sessionmaker: sessionmaker[Session], capsys: pytest.CaptureFixture[str]
) -> None:
    uid = _user(pg_sessionmaker)
    with pg_sessionmaker.begin() as session:
        conn = session.connection()
        conn.exec_driver_sql("ALTER TABLE users ADD CONSTRAINT uq_probe UNIQUE (id, email)")
        conn.exec_driver_sql(
            "CREATE TABLE by_pair (e varchar, u uuid,"
            " FOREIGN KEY (u, e) REFERENCES users (id, email))"
        )
        conn.exec_driver_sql(f"INSERT INTO by_pair VALUES ('{EMAIL}', '{uid}')")  # noqa: S608
    assert run(EMAIL) == 1
    assert "by_pair" in capsys.readouterr().err
    assert _role(pg_sessionmaker, uid) is Role.student


def test_a_neutral_name_in_another_schema_is_not_neutral(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker)
    with pg_sessionmaker.begin() as session:
        conn = session.connection()
        conn.exec_driver_sql("CREATE SCHEMA other")
        conn.exec_driver_sql("CREATE TABLE other.devices (u uuid REFERENCES public.users(id))")
        conn.exec_driver_sql(f"INSERT INTO other.devices VALUES ('{uid}')")  # noqa: S608
    assert run(EMAIL) == 1


def test_a_table_that_references_users_twice_is_seen_through_either_column(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid = _user(pg_sessionmaker)
    other = _user(pg_sessionmaker, email="someone@lemelyig.com")
    with pg_sessionmaker.begin() as session:
        conn = session.connection()
        conn.exec_driver_sql(
            "CREATE TABLE pairs (a uuid REFERENCES users(id), b uuid REFERENCES users(id))"
        )
        conn.exec_driver_sql(f"INSERT INTO pairs VALUES ('{other}', '{uid}')")  # noqa: S608
    assert run(EMAIL) == 1


def test_the_neutral_tables_exist() -> None:
    assert set(Base.metadata.tables) >= cli.NEUTRAL_TABLES


def test_neutral_rows_do_not_block(run: _Runner, pg_sessionmaker: sessionmaker[Session]) -> None:
    uid = _user(pg_sessionmaker)
    _device(pg_sessionmaker, uid)
    _subscribe(pg_sessionmaker, uid)
    AuthTokenService(pg_sessionmaker).mint(uid, AuthTokenPurpose.email_verification)
    assert run(EMAIL, "--dry-run") == 0


def test_the_module_imports_in_a_fresh_process() -> None:
    """The models package has an import cycle the suite's own imports would hide."""
    subprocess.run(
        [sys.executable, "-c", "import scripts.grant_platform_admin"],
        cwd=Path(__file__).resolve().parents[1],
        check=True,
    )


# ── Privacy ───────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("flags", [(), ("--dry-run",)])
@pytest.mark.parametrize("verified", [True, False])
def test_the_full_address_is_never_printed(
    run: _Runner,
    pg_sessionmaker: sessionmaker[Session],
    capfd: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
    verified: bool,
) -> None:
    _user(pg_sessionmaker, verified=verified)
    run(EMAIL, *flags)
    out = capfd.readouterr()
    assert EMAIL not in out.out + out.err
    assert MASKED in out.out + out.err


def test_the_run_log_names_the_account_by_id(
    run: _Runner, pg_sessionmaker: sessionmaker[Session], capsys: pytest.CaptureFixture[str]
) -> None:
    uid = _user(pg_sessionmaker)
    assert run(EMAIL) == 0
    final = capsys.readouterr().out.splitlines()[-1]
    assert str(uid) in final
    assert MASKED in final
    assert "Forgot password" in final


def test_the_replaced_password_is_reported_before_the_lock(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capfd: pytest.CaptureFixture[str],
) -> None:
    """A run cancelled while waiting for the lock must already have said what it did."""
    _user(pg_sessionmaker)
    seen: list[str] = []
    gotrue.on_get = lambda: seen.append(capfd.readouterr().out)
    assert run(EMAIL) == 0
    assert "assword replaced" not in seen[0]
    assert "assword replaced" in seen[1]


@pytest.mark.parametrize("error", [RuntimeError, ValueError, OSError])
def test_an_unexpected_error_prints_only_its_type(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: type[Exception],
) -> None:
    def broken() -> Settings:
        raise error(f"{FAKE_SECRET} {EMAIL}")

    monkeypatch.setattr(cli, "_load_settings", broken)
    assert _Runner(monkeypatch)(EMAIL) == 1
    out = capsys.readouterr()
    assert error.__name__ in out.err
    assert EMAIL not in out.out + out.err
    assert FAKE_SECRET not in out.out + out.err


@pytest.mark.parametrize(
    "url",
    [
        f"postgresql+psycopg://u:{FAKE_SECRET}@h:notaport/db",
        f"{FAKE_SECRET}",
        f"nodialect://u:{FAKE_SECRET}@h/db",
    ],
)
def test_a_malformed_database_url_does_not_leak(tmp_path: Path, url: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "scripts.grant_platform_admin", "--dry-run"],
        cwd=tmp_path,
        env={
            "PATH": "/usr/bin:/bin",
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "ADMIN_EMAIL": EMAIL,
            "LEMELY_DATABASE__URL": url,
            "LEMELY_SUPABASE__SERVICE_ROLE_KEY": FAKE_SECRET,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "Error" in result.stderr
    assert "Traceback" not in result.stderr
    assert FAKE_SECRET not in result.stdout + result.stderr
    assert EMAIL not in result.stdout + result.stderr


def test_the_address_is_not_accepted_on_the_command_line(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(SystemExit):
        _Runner(monkeypatch)(None, EMAIL)


# ── Revoke ────────────────────────────────────────────────────────────────────

REVOKE = {"mode": "revoke", "revoke_to": "student"}
OTHER_ADMIN = "second.admin@lemelyig.com"


def _signed_in_admin(sm: sessionmaker[Session], email: str = EMAIL) -> tuple[uuid.UUID, uuid.UUID]:
    """An admin with a live session, an unused reset and verification link, and push."""
    uid = _user(sm, email, Role.platform_admin)
    device = _device(sm, uid)
    tokens = AuthTokenService(sm)
    tokens.mint(uid, AuthTokenPurpose.password_reset)
    tokens.mint(uid, AuthTokenPurpose.email_verification)
    _subscribe(sm, uid)
    return uid, device


def _untouched(sm: sessionmaker[Session], uid: uuid.UUID, device: uuid.UUID) -> bool:
    return (
        _role(sm, uid) is Role.platform_admin
        and DeviceRegistry(sm).is_session_live(device)
        and _unused_tokens(sm, uid) == 2
        and uid in _subscribers(sm)
    )


@pytest.mark.parametrize("role", [Role.student, Role.teacher])
def test_revoke_demotes_to_the_chosen_role_and_never_calls_gotrue(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    role: Role,
) -> None:
    uid, _ = _signed_in_admin(pg_sessionmaker)
    other = _user(pg_sessionmaker, OTHER_ADMIN, Role.platform_admin)
    assert run(EMAIL, mode="revoke", revoke_to=role.value) == 0
    assert _role(pg_sessionmaker, uid) is role
    assert _role(pg_sessionmaker, other) is Role.platform_admin
    assert gotrue.events == []
    out = capsys.readouterr().out
    assert str(uid) in out
    assert MASKED in out
    assert EMAIL not in out


def test_revoke_ends_every_session_link_and_push_subscription(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid, device = _signed_in_admin(pg_sessionmaker)
    other, other_device = _signed_in_admin(pg_sessionmaker, OTHER_ADMIN)
    second = _device(pg_sessionmaker, uid)
    assert run(EMAIL, **REVOKE) == 0
    registry = DeviceRegistry(pg_sessionmaker)
    assert registry.active_devices(uid) == []
    assert not registry.is_session_live(device)
    assert not registry.is_session_live(second)
    assert _unused_tokens(pg_sessionmaker, uid) == 0
    assert _subscribers(pg_sessionmaker) == {other}
    assert _untouched(pg_sessionmaker, other, other_device)


def test_revoke_dry_run_writes_nothing(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
) -> None:
    uid, device = _signed_in_admin(pg_sessionmaker)
    _user(pg_sessionmaker, OTHER_ADMIN, Role.platform_admin)
    assert run(EMAIL, "--dry-run", **REVOKE) == 0
    assert _untouched(pg_sessionmaker, uid, device)
    assert gotrue.events == []
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    assert "student" in out
    assert str(uid) in out


@pytest.mark.parametrize("flags", [(), ("--dry-run",)])
@pytest.mark.parametrize("role", [Role.student, Role.teacher, Role.parent, Role.school_admin])
def test_revoke_refuses_an_account_that_is_not_an_admin(
    run: _Runner,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
    role: Role,
) -> None:
    uid = _user(pg_sessionmaker, role=role)
    device = _device(pg_sessionmaker, uid)
    AuthTokenService(pg_sessionmaker).mint(uid, AuthTokenPurpose.password_reset)
    _user(pg_sessionmaker, OTHER_ADMIN, Role.platform_admin)
    assert run(EMAIL, *flags, **REVOKE) == 1
    assert "not a platform admin" in capsys.readouterr().err
    assert _role(pg_sessionmaker, uid) is role
    assert DeviceRegistry(pg_sessionmaker).is_session_live(device)
    assert _unused_tokens(pg_sessionmaker, uid) == 1


@pytest.mark.parametrize("flags", [(), ("--dry-run",)])
def test_revoke_refuses_an_account_other_than_the_expected_one(
    run: _Runner,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
) -> None:
    uid, device = _signed_in_admin(pg_sessionmaker)
    other = _user(pg_sessionmaker, OTHER_ADMIN, Role.platform_admin)
    assert run(EMAIL, *flags, expected=str(other), **REVOKE) == 1
    assert "not the expected user" in capsys.readouterr().err
    assert _untouched(pg_sessionmaker, uid, device)


def test_a_real_revoke_needs_the_user_id(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid, device = _signed_in_admin(pg_sessionmaker)
    _user(pg_sessionmaker, OTHER_ADMIN, Role.platform_admin)
    assert run(EMAIL, expected="", **REVOKE) == 1
    assert _untouched(pg_sessionmaker, uid, device)


def test_revoke_refuses_an_unknown_address(
    run: _Runner, pg_sessionmaker: sessionmaker[Session], capsys: pytest.CaptureFixture[str]
) -> None:
    _user(pg_sessionmaker, OTHER_ADMIN, Role.platform_admin)
    assert run(EMAIL, "--dry-run", **REVOKE) == 1
    assert "no account" in capsys.readouterr().err


@pytest.mark.parametrize("flags", [(), ("--dry-run",)])
def test_revoke_refuses_the_last_admin(
    run: _Runner,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
) -> None:
    uid, device = _signed_in_admin(pg_sessionmaker)
    _user(pg_sessionmaker, OTHER_ADMIN, Role.teacher)
    assert run(EMAIL, *flags, **REVOKE) == 1
    assert "last platform admin" in capsys.readouterr().err
    assert _untouched(pg_sessionmaker, uid, device)


@pytest.mark.parametrize("allow", ["false", "", "TRUE", "1", "yes"])
def test_only_an_explicit_true_allows_revoking_the_last_admin(
    run: _Runner, pg_sessionmaker: sessionmaker[Session], allow: str
) -> None:
    uid, device = _signed_in_admin(pg_sessionmaker)
    assert run(EMAIL, allow_last=allow, **REVOKE) == 1
    assert _untouched(pg_sessionmaker, uid, device)


def test_the_last_admin_can_be_revoked_when_allowed(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    uid, device = _signed_in_admin(pg_sessionmaker)
    assert run(EMAIL, allow_last="true", **REVOKE) == 0
    assert _role(pg_sessionmaker, uid) is Role.student
    assert not DeviceRegistry(pg_sessionmaker).is_session_live(device)


def test_two_revokes_cannot_leave_no_admin(
    run: _Runner, pg_sessionmaker: sessionmaker[Session]
) -> None:
    """Every admin row is locked: an admin demoted while we wait is not counted."""
    uid, device = _signed_in_admin(pg_sessionmaker)
    other = _user(pg_sessionmaker, OTHER_ADMIN, Role.platform_admin)
    results: list[int] = []
    with pg_sessionmaker.begin() as holder:
        row = holder.get(User, other, with_for_update=True)
        assert row is not None
        row.role = Role.teacher
        holder.flush()
        worker = threading.Thread(target=lambda: results.append(run(EMAIL, **REVOKE)))
        worker.start()
        worker.join(1.0)
        assert worker.is_alive()
    worker.join(10)
    assert results == [1]
    assert _untouched(pg_sessionmaker, uid, device)


@pytest.mark.parametrize("flags", [(), ("--dry-run",)])
@pytest.mark.parametrize(
    "target", ["", "none", "parent", "school_admin", "platform_admin", "Student"]
)
def test_revoke_needs_student_or_teacher(
    run: _Runner,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
    target: str,
) -> None:
    uid, device = _signed_in_admin(pg_sessionmaker)
    _user(pg_sessionmaker, OTHER_ADMIN, Role.platform_admin)
    assert run(EMAIL, *flags, mode="revoke", revoke_to=target) == 1
    assert "REVOKE_TO_ROLE" in capsys.readouterr().err
    assert _untouched(pg_sessionmaker, uid, device)


@pytest.mark.parametrize(
    "options", [{"revoke_to": "student"}, {"revoke_to": "teacher"}, {"allow_last": "true"}]
)
@pytest.mark.parametrize("mode", [None, "grant"])
def test_a_grant_refuses_the_revoke_options(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    options: dict[str, str],
    mode: str | None,
) -> None:
    uid = _user(pg_sessionmaker)
    assert run(EMAIL, mode=mode, **options) == 1
    assert _role(pg_sessionmaker, uid) is Role.student
    assert gotrue.events == []


@pytest.mark.parametrize("mode", ["grant", "none"])
def test_none_means_no_revoke_target_on_a_grant(
    run: _Runner, pg_sessionmaker: sessionmaker[Session], mode: str
) -> None:
    uid = _user(pg_sessionmaker)
    assert run(EMAIL, mode="grant", revoke_to="none" if mode == "none" else "") == 0
    assert _role(pg_sessionmaker, uid) is Role.platform_admin


@pytest.mark.parametrize("revoke_to", ["", "student"])
@pytest.mark.parametrize("mode", ["Revoke", "demote", " grant"])
def test_refuses_an_unknown_mode(
    run: _Runner,
    gotrue: _GoTrue,
    pg_sessionmaker: sessionmaker[Session],
    capsys: pytest.CaptureFixture[str],
    mode: str,
    revoke_to: str,
) -> None:
    """Neither a grant (a no-op on an admin) nor a revoke (which would succeed here)."""
    uid, device = _signed_in_admin(pg_sessionmaker)
    _user(pg_sessionmaker, OTHER_ADMIN, Role.platform_admin)
    assert run(EMAIL, mode=mode, revoke_to=revoke_to) == 1
    assert "MODE must be grant or revoke" in capsys.readouterr().err
    assert _untouched(pg_sessionmaker, uid, device)
    assert gotrue.events == []
