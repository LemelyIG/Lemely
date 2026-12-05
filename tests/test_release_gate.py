"""The gate that lets reference data be released only into production (R1).

Unlike the staging gate, an unset ``K_SERVICE`` is refused: a laptop pointed at production must
not commit.
"""

from __future__ import annotations

import itertools
import uuid
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from lemely.auth.tokens import mint_access_token, mint_elevated_token
from lemely.db.models.enums import Role
from lemely.reference_admin.gate import reference_writable, release_writable
from lemely.runtime.config import Settings
from lemely.web.deps import (
    AuthContext,
    get_device_registry,
    get_settings,
    get_user_mirror,
    require_release_commit,
    require_release_writes,
)
from tests.auth_fakes import FakeDeviceRegistry, FakeUserMirror

STAGING_SERVICE = "lemely-backend-staging"
PRODUCTION_SERVICE = "lemely-backend-production"


def _settings(environment: str | None) -> Settings:
    return Settings.model_validate(
        {"environment": environment, "supabase": {"jwt_secret": "a" * 48}}
    )


@pytest.mark.parametrize(
    ("environment", "k_service", "expected"),
    [
        ("production", PRODUCTION_SERVICE, True),
        ("production", None, False),
        ("production", "lemely-worker-production", False),
        ("production", STAGING_SERVICE, False),
        ("staging", PRODUCTION_SERVICE, False),
        (None, PRODUCTION_SERVICE, False),
        ("production", "", False),
        ("production", PRODUCTION_SERVICE.upper(), False),
        ("production", PRODUCTION_SERVICE + "-2", False),
        ("staging", None, False),
        (None, None, False),
    ],
)
def test_release_writable_only_in_the_production_service(
    environment: str | None, k_service: str | None, expected: bool
) -> None:
    assert release_writable(_settings(environment), k_service) is expected


def test_no_settings_open_both_gates() -> None:
    services = (None, "", STAGING_SERVICE, PRODUCTION_SERVICE, "lemely-worker-production", "x")
    for environment, k_service in itertools.product(("staging", "production", None), services):
        settings = _settings(environment)
        both = reference_writable(settings, k_service) and release_writable(settings, k_service)
        assert not both, (environment, k_service)


# ── the dependencies ─────────────────────────────────────────────────────────


def _client(
    settings: Settings, *, stored: Role = Role.platform_admin, token: Role = Role.platform_admin
) -> tuple[TestClient, dict[str, str], dict[str, str], list[str]]:
    mirror, uid = FakeUserMirror(), uuid.uuid4()
    devices = FakeDeviceRegistry(mirror)
    mirror.upsert(uid, email="admin@lemelyig.com", role=Role.platform_admin)
    sid = devices.register_login(uid, allow_platform_admin=True).session_id
    mirror.upsert(uid, email="admin@lemelyig.com", role=stored)
    app = FastAPI()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_user_mirror] = lambda: mirror
    app.dependency_overrides[get_device_registry] = lambda: devices
    ran: list[str] = []

    @app.post("/write")
    def write(auth: Annotated[AuthContext, Depends(require_release_writes)]) -> dict[str, str]:
        ran.append("write")
        return {"userId": auth.user_id}

    @app.post("/commit")
    def commit(auth: Annotated[AuthContext, Depends(require_release_commit)]) -> dict[str, str]:
        ran.append("commit")
        return {"userId": auth.user_id}

    bearer = mint_access_token(
        user_id=uid, settings=settings, app_role=token.value, provider="email", session_id=sid
    )
    elevated = mint_elevated_token(user_id=uid, session_id=str(sid), settings=settings)
    headers = {"Authorization": f"Bearer {bearer}"}
    return TestClient(app), headers, {**headers, "X-Lemely-Elevated": elevated}, ran


def _service(monkeypatch: pytest.MonkeyPatch, k_service: str | None) -> None:
    monkeypatch.delenv("K_SERVICE", raising=False)
    if k_service is not None:
        monkeypatch.setenv("K_SERVICE", k_service)


def test_release_dependencies_pass_in_the_production_service(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _service(monkeypatch, PRODUCTION_SERVICE)
    client, headers, elevated, ran = _client(_settings("production"))
    assert client.post("/write", headers=headers).status_code == 200
    assert client.post("/commit", headers=elevated).status_code == 200
    assert ran == ["write", "commit"]


@pytest.mark.parametrize(
    ("environment", "k_service"),
    [
        ("production", None),
        ("production", STAGING_SERVICE),
        ("staging", PRODUCTION_SERVICE),
        ("staging", None),
        (None, PRODUCTION_SERVICE),
    ],
)
@pytest.mark.parametrize("path", ["/write", "/commit"])
def test_release_dependencies_are_409_anywhere_else(
    monkeypatch: pytest.MonkeyPatch, environment: str | None, k_service: str | None, path: str
) -> None:
    """The environment is judged before elevation: an elevated caller is refused just the same."""
    _service(monkeypatch, k_service)
    client, headers, elevated, ran = _client(_settings(environment))
    for sent in (headers, elevated):
        res = client.post(path, headers=sent)
        assert (res.status_code, res.json()) == (409, {"detail": {"code": "release_in_production"}})
    assert ran == []


def test_commit_without_elevation_is_403(monkeypatch: pytest.MonkeyPatch) -> None:
    _service(monkeypatch, PRODUCTION_SERVICE)
    client, headers, elevated, ran = _client(_settings("production"))
    res = client.post("/commit", headers=headers)
    assert (res.status_code, res.json()) == (403, {"detail": {"code": "elevation_required"}})
    res = client.post(
        "/commit", headers={**headers, "X-Lemely-Elevated": "x" + elevated["X-Lemely-Elevated"][1:]}
    )
    assert res.status_code == 403
    assert ran == []


@pytest.mark.parametrize("environment", ["staging", "production", None])
@pytest.mark.parametrize("path", ["/write", "/commit"])
def test_auth_is_judged_before_the_environment(
    monkeypatch: pytest.MonkeyPatch, environment: str | None, path: str
) -> None:
    _service(monkeypatch, PRODUCTION_SERVICE)
    settings = _settings(environment)
    client, _, elevated, ran = _client(settings, stored=Role.teacher)
    assert client.post(path).status_code == 401
    assert client.post(path, headers=elevated).status_code == 403  # demoted, live token
    client, _, elevated, _ = _client(settings, token=Role.school_admin)
    assert client.post(path, headers=elevated).status_code == 403
    assert ran == []
