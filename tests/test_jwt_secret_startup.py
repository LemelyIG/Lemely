"""A deployed service never starts with a JWT secret anyone could know or guess."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from lemely.runtime.config import Settings, SupabaseSettings
from lemely.web.app import create_app

DEFAULT = SupabaseSettings().jwt_secret.get_secret_value()
STRONG = "unit-test-only-" + "k" * 48


def _start(secret: str, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings.model_validate({"supabase": {"jwt_secret": secret}})
    monkeypatch.setattr("lemely.web.app.get_settings", lambda: settings)
    with TestClient(create_app()):
        pass


@pytest.mark.parametrize("service", ["lemely-backend-production", "lemely-backend-staging", "new"])
@pytest.mark.parametrize(
    "secret",
    [DEFAULT, f"  {DEFAULT}\n", "", "   ", "a" * 31],
)
def test_a_deployed_service_refuses_a_bad_secret(
    service: str, secret: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("K_SERVICE", service)
    with pytest.raises(RuntimeError, match="LEMELY_SUPABASE__JWT_SECRET") as caught:
        _start(secret, monkeypatch)
    if secret.strip():
        assert secret.strip() not in str(caught.value)


def test_a_deployed_service_starts_with_a_strong_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("K_SERVICE", "lemely-backend-production")
    _start(STRONG, monkeypatch)


def test_a_laptop_still_starts_with_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("K_SERVICE", raising=False)
    _start(DEFAULT, monkeypatch)
