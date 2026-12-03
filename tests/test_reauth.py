"""``POST /api/auth/reauth``: a platform admin's password becomes a ten-minute token."""

from __future__ import annotations

import random
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from structlog.testing import capture_logs

from lemely.auth.cooldown import CooldownStore
from lemely.auth.gotrue import HttpGoTrueBackend
from lemely.auth.otp import OtpStore
from lemely.auth.service import AuthService
from lemely.auth.tokens import decode_elevated_token, mint_access_token
from lemely.db import models
from lemely.db.base import Base
from lemely.db.models import AuthCooldown
from lemely.db.models.enums import Role
from lemely.runtime.config import Settings
from lemely.web import deps
from lemely.web.app import create_app
from lemely.web.deps import (
    get_auth_service,
    get_device_registry,
    get_reauth_cooldown_store,
    get_settings,
    get_user_mirror,
    reset_singletons,
)
from tests.auth_fakes import FakeDeviceRegistry, FakeGoTrueBackend, FakeUserMirror

if TYPE_CHECKING:
    from collections.abc import Iterator

    from fastapi import FastAPI
    from httpx import Response

models.import_all_models()


class _NoSms:
    delivers_out_of_band = False

    def send_code(self, phone: str, code: str) -> None:
        raise AssertionError("re-auth sends nothing")


@dataclass
class Ctx:
    app: FastAPI
    client: TestClient
    settings: Settings
    gotrue: FakeGoTrueBackend
    mirror: FakeUserMirror
    devices: FakeDeviceRegistry
    user_id: uuid.UUID = field(default_factory=uuid.uuid4)
    session_id: str = ""


@pytest.fixture
def ctx() -> Iterator[Ctx]:
    settings = Settings.model_validate({"access": {"allowed_email_domains": []}})
    gotrue, mirror = FakeGoTrueBackend(), FakeUserMirror()
    devices = FakeDeviceRegistry(mirror)
    service = AuthService(
        gotrue=gotrue,
        mirror=mirror,
        sms=_NoSms(),
        otp_store=OtpStore(
            clock=lambda: datetime.now(UTC),
            rng=random.Random(7),
            ttl_seconds=300,
            max_attempts=5,
            code_length=6,
        ),
        settings=settings,
        device_registry=devices,  # type: ignore[arg-type]
    )
    cooldown = CooldownStore(clock=lambda: datetime.now(UTC), min_seconds=0)
    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_auth_service] = lambda: service
    app.dependency_overrides[get_user_mirror] = lambda: mirror
    app.dependency_overrides[get_device_registry] = lambda: devices
    app.dependency_overrides[get_reauth_cooldown_store] = lambda: cooldown
    try:
        yield Ctx(app, TestClient(app), settings, gotrue, mirror, devices)
    finally:
        app.dependency_overrides.clear()
        reset_singletons()


def _admin(ctx: Ctx, *, role: Role = Role.platform_admin, session: bool = True) -> dict[str, str]:
    user = ctx.gotrue.admin_create_user("admin@lemelyig.com", "right-pw", role.value)
    ctx.mirror.upsert(user.id, email=user.email, role=role)
    ctx.user_id = user.id
    sid = None
    if session:
        sid = ctx.devices.register_login(user.id, allow_platform_admin=True).session_id
    ctx.session_id = str(sid)
    token = mint_access_token(
        user_id=user.id,
        settings=ctx.settings,
        app_role=role.value,
        provider="email",
        email=user.email,
        session_id=sid,
    )
    return {"Authorization": f"Bearer {token}"}


def _post(ctx: Ctx, headers: dict[str, str], password: str = "right-pw") -> Response:
    return ctx.client.post("/api/auth/reauth", json={"password": password}, headers=headers)


def test_the_right_password_returns_a_token_bound_to_this_session(ctx: Ctx) -> None:
    res = _post(ctx, _admin(ctx))
    assert res.status_code == 200
    assert res.json()["expiresInSeconds"] == 600
    claims = decode_elevated_token(res.json()["elevatedToken"], ctx.settings)
    assert (claims.sub, claims.session_id) == (str(ctx.user_id), ctx.session_id)


def test_a_wrong_password_is_403_and_says_nothing_about_gotrue(ctx: Ctx) -> None:
    res = _post(ctx, _admin(ctx), "nope")
    assert res.status_code == 403
    assert res.json()["detail"] == {"code": "wrong_password"}


def test_no_bearer_is_401(ctx: Ctx) -> None:
    assert _post(ctx, {}).status_code == 401


@pytest.mark.parametrize("role", [r for r in Role if r is not Role.platform_admin])
def test_every_other_role_is_403(ctx: Ctx, role: Role) -> None:
    assert _post(ctx, _admin(ctx, role=role)).status_code == 403


def test_a_demoted_admin_with_a_live_token_is_403(ctx: Ctx) -> None:
    headers = _admin(ctx)
    ctx.mirror.rows[ctx.user_id].role = Role.teacher
    res = _post(ctx, headers)
    assert res.status_code == 403
    assert "elevatedToken" not in res.text


def test_a_token_without_a_session_is_refused(ctx: Ctx) -> None:
    res = _post(ctx, _admin(ctx, session=False))
    assert (res.status_code, res.json()["detail"]) == (403, {"code": "session_required"})


def test_the_stored_email_is_checked_not_the_tokens(ctx: Ctx) -> None:
    headers = _admin(ctx)
    other = ctx.gotrue.admin_create_user("other@lemelyig.com", "other-pw", "platform_admin")
    ctx.mirror.rows[ctx.user_id].email = other.email  # GoTrue now answers as another user
    assert _post(ctx, headers, "other-pw").status_code == 403


def test_attempts_are_throttled_per_user_including_wrong_ones(ctx: Ctx) -> None:
    store = CooldownStore(clock=lambda: datetime.now(UTC), min_seconds=5)
    ctx.app.dependency_overrides[get_reauth_cooldown_store] = lambda: store
    headers = _admin(ctx)
    assert _post(ctx, headers, "nope").status_code == 403
    assert _post(ctx, headers).status_code == 429


def test_an_empty_password_is_422(ctx: Ctx) -> None:
    assert _post(ctx, _admin(ctx), "").status_code == 422


UPSTREAM = "upstream-detail-9f2"


def _break_gotrue(ctx: Ctx, monkeypatch: pytest.MonkeyPatch, failure: int | str) -> None:
    """Put the real HTTP backend behind the service, failing as ``failure`` says."""
    key = None if failure == "no anon key" else SecretStr("anon")
    supabase = ctx.settings.supabase.model_copy(update={"anon_key": key})
    backend = HttpGoTrueBackend(ctx.settings.model_copy(update={"supabase": supabase}))

    def post(url: str, **_kwargs: object) -> httpx.Response:
        request = httpx.Request("POST", url)
        if isinstance(failure, str):
            raise httpx.ReadTimeout(UPSTREAM, request=request)
        return httpx.Response(failure, text=UPSTREAM, request=request)

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(ctx.gotrue, "password_grant", backend.password_grant)


@pytest.mark.parametrize("failure", [401, 403, 429, 500, 503, "timeout", "no anon key"])
def test_an_auth_outage_is_503_and_never_a_wrong_password(
    ctx: Ctx, monkeypatch: pytest.MonkeyPatch, failure: int | str
) -> None:
    headers = _admin(ctx)
    _break_gotrue(ctx, monkeypatch, failure)
    ctx.client = TestClient(ctx.app, raise_server_exceptions=False)

    with capture_logs() as logs:
        res = _post(ctx, headers)

    assert (res.status_code, res.json()) == (503, {"detail": {"code": "auth_unavailable"}})
    assert "no-store" in res.headers["cache-control"]
    assert [e for e in logs if e["event"] == "auth.reauth"] == [
        {
            "event": "auth.reauth",
            "log_level": "info",
            "user_id": str(ctx.user_id),
            "ok": False,
            "code": "auth_unavailable",
        }
    ]
    assert UPSTREAM not in str(logs)


def test_a_rejected_grant_from_the_real_backend_is_still_a_wrong_password(
    ctx: Ctx, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = _admin(ctx)
    _break_gotrue(ctx, monkeypatch, 400)
    res = _post(ctx, headers)
    assert (res.status_code, res.json()) == (403, {"detail": {"code": "wrong_password"}})


@pytest.mark.parametrize(
    ("failure", "status", "body"),
    [
        *(
            (code, 401, f'{{"detail":"GoTrue password-grant failed ({code}): {UPSTREAM}"}}')
            for code in (400, 401, 403, 429, 500, 503)
        ),
        ("no anon key", 401, '{"detail":"Supabase anon key is not configured."}'),
        ("timeout", 500, "Internal Server Error"),
    ],
)
def test_login_answers_an_auth_outage_as_it_always_has(
    ctx: Ctx, monkeypatch: pytest.MonkeyPatch, failure: int | str, status: int, body: str
) -> None:
    """Known and unknown addresses get the same answer, so an outage reveals no account."""
    _admin(ctx)
    _break_gotrue(ctx, monkeypatch, failure)
    client = TestClient(ctx.app, raise_server_exceptions=False)

    for email in ("admin@lemelyig.com", "nobody@lemelyig.com"):
        res = client.post("/api/auth/login", json={"email": email, "password": "right-pw"})
        assert (res.status_code, res.text) == (status, body)


@pytest.fixture
def pg() -> Iterator[sessionmaker[Session]]:
    base = make_url(Settings().database.url)
    server = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with server.connect():
            pass
    except OperationalError:
        server.dispose()
        pytest.skip("local Postgres not reachable")
    name = f"lemely_test_{uuid.uuid4().hex[:12]}"
    with server.connect() as conn:
        conn.execute(sa.text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(base.set(database=name))
    try:
        Base.metadata.create_all(engine)
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()
        with server.connect() as conn:
            conn.execute(sa.text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        server.dispose()


def test_the_real_store_throttles_one_user_for_five_seconds(
    ctx: Ctx, pg: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    class Clock(datetime):
        instant = datetime(2026, 1, 1, tzinfo=UTC)

        @classmethod
        def now(cls, tz: object = None) -> datetime:  # type: ignore[override]
            return cls.instant

    monkeypatch.setattr(deps, "datetime", Clock)
    monkeypatch.setattr(deps, "get_sessionmaker", lambda _settings: pg)
    del ctx.app.dependency_overrides[get_reauth_cooldown_store]
    get_reauth_cooldown_store.cache_clear()
    headers = _admin(ctx)

    assert _post(ctx, headers, "nope").status_code == 403
    Clock.instant += timedelta(seconds=4, milliseconds=999)
    assert _post(ctx, headers).status_code == 429
    Clock.instant += timedelta(milliseconds=1)
    assert _post(ctx, headers).status_code == 200

    with pg() as session:
        assert session.scalars(sa.select(AuthCooldown.purpose)).all() == ["reauth"]
    # Another account is not held up by this one.
    get_reauth_cooldown_store().check_and_stamp(str(uuid.uuid4()))
