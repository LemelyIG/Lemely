"""The elevated token is its own kind: never a bearer, never longer than ten minutes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import jwt
import pytest

from lemely.auth.tokens import (
    TokenError,
    decode_elevated_token,
    decode_token,
    mint_access_token,
    mint_elevated_token,
)
from lemely.runtime.config import Settings
from lemely.runtime.errors import AuthError

S = Settings.model_validate({"supabase": {"jwt_secret": "a" * 48}})
OTHER = Settings.model_validate({"supabase": {"jwt_secret": "b" * 48}})
UID = uuid.uuid4()


def _mint(**kw: object) -> str:
    return mint_elevated_token(user_id=UID, session_id="sess", settings=S, **kw)  # type: ignore[arg-type]


def test_round_trip_and_ten_minute_life() -> None:
    claims = decode_elevated_token(_mint(), S)
    assert (claims.sub, claims.session_id) == (str(UID), "sess")
    raw = jwt.decode(_mint(), "a" * 48, algorithms=["HS256"], audience="lemely-elevated")
    assert raw["exp"] - raw["iat"] == 600
    assert raw["typ"] == "elevated"


def test_expired_is_refused() -> None:
    with pytest.raises(TokenError):
        decode_elevated_token(_mint(now=datetime.now(UTC) - timedelta(seconds=601)), S)


def test_the_other_environments_secret_is_refused() -> None:
    with pytest.raises(TokenError):
        decode_elevated_token(_mint(), OTHER)


def test_it_is_not_a_bearer_and_a_bearer_is_not_it() -> None:
    with pytest.raises(AuthError):
        decode_token(_mint(), S)
    access = mint_access_token(
        user_id=UID,
        settings=S,
        app_role="platform_admin",
        provider="email",
        session_id=uuid.uuid4(),
    )
    with pytest.raises(TokenError):
        decode_elevated_token(access, S)


@pytest.mark.parametrize("drop", ["exp", "iat", "aud", "typ", "sub", "session_id"])
def test_every_claim_is_required(drop: str) -> None:
    now = int(datetime.now(UTC).timestamp())
    payload = {
        "sub": str(UID),
        "session_id": "sess",
        "aud": "lemely-elevated",
        "typ": "elevated",
        "iat": now,
        "exp": now + 60,
    }
    del payload[drop]
    with pytest.raises(TokenError):
        decode_elevated_token(jwt.encode(payload, "a" * 48, algorithm="HS256"), S)


def test_wrong_typ_and_empty_session_are_refused() -> None:
    now = int(datetime.now(UTC).timestamp())
    base = {
        "sub": str(UID),
        "session_id": "sess",
        "aud": "lemely-elevated",
        "typ": "elevated",
        "iat": now,
        "exp": now + 60,
    }
    for change in ({"typ": "refresh"}, {"session_id": ""}, {"session_id": None}):
        with pytest.raises(TokenError):
            decode_elevated_token(jwt.encode({**base, **change}, "a" * 48, algorithm="HS256"), S)
