"""The gate that keeps reference data read only everywhere but staging (D1).

Anything unset, misspelt or contradicting the Cloud Run service name is read only.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Annotated

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from structlog.testing import capture_logs

from lemely.auth.tokens import mint_access_token
from lemely.db.models.enums import Role
from lemely.reference_admin.gate import reference_writable
from lemely.runtime.config import Settings
from lemely.web.deps import (
    AuthContext,
    get_device_registry,
    get_settings,
    get_user_mirror,
    require_reference_writes,
)
from tests.auth_fakes import FakeDeviceRegistry, FakeUserMirror
from tests.test_deploy_evidence_bucket import _deploy_env_vars

STAGING_SERVICE = "lemely-backend-staging"
PRODUCTION_SERVICE = "lemely-backend-production"


def _settings(environment: str | None) -> Settings:
    return Settings.model_validate(
        {"environment": environment, "supabase": {"jwt_secret": "a" * 48}}
    )


@pytest.mark.parametrize(
    ("environment", "k_service", "expected"),
    [
        ("staging", None, True),
        ("staging", STAGING_SERVICE, True),
        ("staging", PRODUCTION_SERVICE, False),
        ("staging", "other", False),
        ("staging", "", False),
        ("staging", STAGING_SERVICE.upper(), False),
        ("staging", STAGING_SERVICE + "-2", False),
        ("production", STAGING_SERVICE, False),
        ("production", PRODUCTION_SERVICE, False),
        ("production", None, False),
        (None, None, False),
        (None, STAGING_SERVICE, False),
    ],
)
def test_writable_only_in_staging(
    environment: str | None, k_service: str | None, expected: bool
) -> None:
    assert reference_writable(_settings(environment), k_service) is expected


@pytest.mark.parametrize("blank", ["", "  "])
def test_empty_environment_is_none(monkeypatch: pytest.MonkeyPatch, blank: str) -> None:
    monkeypatch.setenv("LEMELY_ENVIRONMENT", blank)
    assert Settings().environment is None


def test_environment_defaults_to_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LEMELY_ENVIRONMENT", raising=False)
    assert Settings(_env_file=None).environment is None  # type: ignore[call-arg]


@pytest.mark.parametrize("value", ["staging", "production"])
def test_environment_is_read_from_the_process(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("LEMELY_ENVIRONMENT", value)
    assert Settings().environment == value


@pytest.mark.parametrize("value", ["stage", "Staging", "prod", "staging ", "production2"])
def test_unknown_environment_is_read_only_and_never_blocks_boot(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """D1: a misspelt label must not stop the service; it is unset, so writes are refused."""
    monkeypatch.setenv("LEMELY_ENVIRONMENT", value)
    with capture_logs() as logs:
        settings = Settings()
    assert settings.environment is None
    assert reference_writable(settings, None) is False
    warnings = [e for e in logs if e["event"] == "environment_unknown"]
    assert warnings == [
        {
            "event": "environment_unknown",
            "log_level": "warning",
            "length": len(value),
            "type": "str",
        }
    ]
    assert value.strip() not in repr(logs)


@pytest.mark.parametrize("value", [5, ["staging"]])
def test_non_text_environment_is_read_only(value: object) -> None:
    with capture_logs() as logs:
        settings = Settings.model_validate(
            {"environment": value, "supabase": {"jwt_secret": "a" * 48}}
        )
    assert settings.environment is None
    assert [e["type"] for e in logs if e["event"] == "environment_unknown"] == [
        type(value).__name__
    ]


def test_deploy_sets_the_environment() -> None:
    root = Path(__file__).resolve().parent.parent
    line = "LEMELY_ENVIRONMENT=${{ needs.resolve-env.outputs.environment }}"
    assert line in (root / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
    assert (
        _deploy_env_vars()["LEMELY_ENVIRONMENT"] == "${{ needs.resolve-env.outputs.environment }}"
    )


def test_deploy_names_the_service_the_gate_expects() -> None:
    """A renamed Cloud Run service must fail here, not silently turn staging read only."""
    root = Path(__file__).resolve().parent.parent
    text = (root / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
    prefix = STAGING_SERVICE.removesuffix("staging")
    assert f"service: {prefix}${{{{ needs.resolve-env.outputs.environment }}}}" in text


# ── the dependency ───────────────────────────────────────────────────────────


def _client(
    settings: Settings, *, stored: Role = Role.platform_admin, token: Role = Role.platform_admin
) -> tuple[TestClient, dict[str, str], list[str]]:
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
    def write(auth: Annotated[AuthContext, Depends(require_reference_writes)]) -> dict[str, str]:
        ran.append(auth.user_id)
        return {"userId": auth.user_id}

    bearer = mint_access_token(
        user_id=uid, settings=settings, app_role=token.value, provider="email", session_id=sid
    )
    return TestClient(app), {"Authorization": f"Bearer {bearer}"}, ran


def test_write_dependency_passes_in_staging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K_SERVICE", STAGING_SERVICE)
    client, headers, ran = _client(_settings("staging"))
    assert client.post("/write", headers=headers).status_code == 200
    assert len(ran) == 1


@pytest.mark.parametrize(
    ("environment", "k_service"),
    [("production", None), (None, None), ("staging", PRODUCTION_SERVICE), ("staging", "other")],
)
def test_write_dependency_is_409_anywhere_else(
    monkeypatch: pytest.MonkeyPatch, environment: str | None, k_service: str | None
) -> None:
    monkeypatch.delenv("K_SERVICE", raising=False)
    if k_service is not None:
        monkeypatch.setenv("K_SERVICE", k_service)
    client, headers, ran = _client(_settings(environment))
    res = client.post("/write", headers=headers)
    assert (res.status_code, res.json()) == (409, {"detail": {"code": "edit_in_staging"}})
    assert ran == []


@pytest.mark.parametrize("environment", ["staging", "production", None])
def test_auth_is_judged_before_the_environment(
    monkeypatch: pytest.MonkeyPatch, environment: str | None
) -> None:
    monkeypatch.delenv("K_SERVICE", raising=False)
    settings = _settings(environment)
    client, headers, ran = _client(settings, stored=Role.teacher)
    assert client.post("/write").status_code == 401
    assert client.post("/write", headers=headers).status_code == 403  # demoted, live token
    client, headers, _ = _client(settings, token=Role.school_admin)
    assert client.post("/write", headers=headers).status_code == 403
    assert ran == []
