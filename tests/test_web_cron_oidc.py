"""``require_cron_oidc`` against real signed tokens.

Google's verifier runs; only its key fetch is faked.
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from google.auth import crypt, jwt
from google.auth.exceptions import TransportError
from google.oauth2 import id_token
from structlog.testing import capture_logs

from lemely.web.cron_auth import require_cron_oidc

AUDIENCE = "https://backend.run.app"
INVOKER = "runtime@project.iam.gserviceaccount.com"


def _keypair() -> tuple[crypt.RSASigner, bytes]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    return crypt.RSASigner.from_string(private, key_id="k1"), public


SIGNER, PUBLIC = _keypair()
OTHER_SIGNER, _ = _keypair()


@pytest.fixture(autouse=True)
def _local_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(id_token, "_fetch_certs", lambda *_a: {"k1": PUBLIC})


def _bearer(signer: crypt.RSASigner = SIGNER, **over: Any) -> str:
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": AUDIENCE,
        "email": INVOKER,
        "email_verified": True,
        "iat": now - 5,
        "exp": now + 600,
    } | over
    return "Bearer " + jwt.encode(signer, claims).decode()


def _check(authorization: str | None) -> None:
    require_cron_oidc(authorization, audience=AUDIENCE, service_account=INVOKER)


def test_a_signed_token_for_this_backend_is_accepted() -> None:
    _check(_bearer())


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "Bearer not-a-token",
        _bearer(OTHER_SIGNER),
        _bearer(aud="https://other.run.app"),
        _bearer(iat=int(time.time()) - 7200, exp=int(time.time()) - 3600),
        _bearer(iss="https://example.test"),
        _bearer(email="other@project.iam.gserviceaccount.com"),
        _bearer(email_verified=False),
    ],
    ids=["none", "garbage", "signature", "audience", "expired", "issuer", "email", "unverified"],
)
def test_a_wrong_token_is_refused_and_the_refusal_is_logged(authorization: str | None) -> None:
    with capture_logs() as logs, pytest.raises(HTTPException) as refused:
        _check(authorization)
    assert refused.value.status_code == 403
    (entry,) = [e for e in logs if e["event"] == "cron_oidc_refused"]
    assert entry["reason"]
    token = (authorization or "Bearer ").partition(" ")[2]
    assert not token or token not in str(logs)


def test_an_unreachable_key_server_is_a_503_so_the_caller_retries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def down(*_a: object) -> None:
        raise TransportError("certs unreachable")

    monkeypatch.setattr(id_token, "_fetch_certs", down)
    with pytest.raises(HTTPException) as refused:
        _check(_bearer())
    assert refused.value.status_code == 503
