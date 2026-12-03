"""``require_elevated``: only this caller's own, live, unexpired elevated token passes."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from lemely.auth.tokens import mint_access_token, mint_elevated_token
from lemely.db.models.enums import Role
from lemely.runtime.config import Settings
from lemely.web.deps import (
    AuthContext,
    get_device_registry,
    get_settings,
    get_user_mirror,
    require_elevated,
)
from tests.auth_fakes import FakeDeviceRegistry, FakeUserMirror

if TYPE_CHECKING:
    from httpx import Response

SETTINGS = Settings.model_validate({"supabase": {"jwt_secret": "a" * 48}})
OTHER_SETTINGS = Settings.model_validate({"supabase": {"jwt_secret": "b" * 48}})


@dataclass
class Ctx:
    client: TestClient
    mirror: FakeUserMirror
    devices: FakeDeviceRegistry
    uid: uuid.UUID
    sid: uuid.UUID
    bearer: str
    sessionless_bearer: str
    good: str


def _bearer(uid: uuid.UUID, sid: uuid.UUID | None) -> str:
    return mint_access_token(
        user_id=uid,
        settings=SETTINGS,
        app_role=Role.platform_admin.value,
        provider="email",
        session_id=sid,
    )


@pytest.fixture
def ctx() -> Ctx:
    mirror, uid = FakeUserMirror(), uuid.uuid4()
    devices = FakeDeviceRegistry(mirror)
    mirror.upsert(uid, email="admin@lemelyig.com", role=Role.platform_admin)
    sid = devices.register_login(uid, allow_platform_admin=True).session_id
    app = FastAPI()
    app.dependency_overrides[get_settings] = lambda: SETTINGS
    app.dependency_overrides[get_user_mirror] = lambda: mirror
    app.dependency_overrides[get_device_registry] = lambda: devices

    @app.post("/danger")
    def danger(auth: Annotated[AuthContext, Depends(require_elevated)]) -> dict[str, str]:
        return {"userId": auth.user_id}

    return Ctx(
        client=TestClient(app),
        mirror=mirror,
        devices=devices,
        uid=uid,
        sid=sid,
        bearer=_bearer(uid, sid),
        sessionless_bearer=_bearer(uid, None),
        good=mint_elevated_token(user_id=uid, session_id=str(sid), settings=SETTINGS),
    )


def call(ctx: Ctx, elevated: str | None, *, bearer: str | None = None) -> Response:
    headers = {"Authorization": f"Bearer {bearer or ctx.bearer}"}
    if elevated is not None:
        headers["X-Lemely-Elevated"] = elevated
    return ctx.client.post("/danger", headers=headers)


def _expired(ctx: Ctx) -> str:
    return mint_elevated_token(
        user_id=ctx.uid,
        session_id=str(ctx.sid),
        settings=SETTINGS,
        now=datetime.now(UTC) - timedelta(seconds=601),
    )


def _another_user(ctx: Ctx) -> str:
    return mint_elevated_token(user_id=uuid.uuid4(), session_id=str(ctx.sid), settings=SETTINGS)


def _another_live_session(ctx: Ctx) -> str:
    other = ctx.devices.register_login(ctx.uid, allow_platform_admin=True).session_id
    return mint_elevated_token(user_id=ctx.uid, session_id=str(other), settings=SETTINGS)


def _another_secret(ctx: Ctx) -> str:
    return mint_elevated_token(user_id=ctx.uid, session_id=str(ctx.sid), settings=OTHER_SETTINGS)


@pytest.mark.parametrize(
    "make",
    [
        pytest.param(lambda ctx: None, id="missing"),
        pytest.param(lambda ctx: "", id="empty"),
        pytest.param(lambda ctx: "not-a-token", id="garbage"),
        pytest.param(_expired, id="expired"),
        pytest.param(_another_user, id="another-user"),
        pytest.param(_another_live_session, id="another-session"),
        pytest.param(_another_secret, id="another-secret"),
        pytest.param(lambda ctx: ctx.bearer, id="the-access-token"),
    ],
)
def test_anything_but_this_callers_own_token_is_refused(ctx: Ctx, make) -> None:  # type: ignore[no-untyped-def]
    res = call(ctx, make(ctx))
    assert (res.status_code, res.json()["detail"]) == (403, {"code": "elevation_required"})


def test_a_matching_token_passes(ctx: Ctx) -> None:
    res = call(ctx, ctx.good)
    assert (res.status_code, res.json()) == (200, {"userId": str(ctx.uid)})


def test_a_bearer_without_a_session_never_passes(ctx: Ctx) -> None:
    """``None`` must not equal a missing claim, nor the string ``"None"``."""
    for elevated in (
        ctx.good,
        mint_elevated_token(user_id=ctx.uid, session_id="None", settings=SETTINGS),
    ):
        res = call(ctx, elevated, bearer=ctx.sessionless_bearer)
        assert (res.status_code, res.json()["detail"]) == (403, {"code": "elevation_required"})


def test_a_signed_out_session_is_401_even_with_a_live_elevated_token(ctx: Ctx) -> None:
    ctx.devices.rows[ctx.sid]["revoked"] = True
    assert call(ctx, ctx.good).status_code == 401


def test_a_demoted_admin_is_403(ctx: Ctx) -> None:
    ctx.mirror.rows[ctx.uid].role = Role.teacher
    assert call(ctx, ctx.good).status_code == 403


def test_an_elevated_token_alone_is_401(ctx: Ctx) -> None:
    res = ctx.client.post("/danger", headers={"X-Lemely-Elevated": ctx.good})
    assert res.status_code == 401
