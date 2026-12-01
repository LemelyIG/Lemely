"""Authentication checks for scheduled internal endpoints."""

from __future__ import annotations

import hmac
from functools import partial
from typing import TYPE_CHECKING

from fastapi import HTTPException
from google.auth import exceptions as google_auth_errors
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import id_token

if TYPE_CHECKING:
    from pydantic import SecretStr


def require_cron_secret(configured: SecretStr | None, presented: str | None) -> None:
    """Refuse unless the caller presented the configured secret in ``X-Cron-Secret``.

    An unset secret hides the endpoint (404); a missing, wrong or empty one is a 403. The
    comparison is constant-time.
    """
    if configured is None:
        raise HTTPException(status_code=404, detail="Not found")
    expected = configured.get_secret_value()
    if (
        not expected
        or presented is None
        or not hmac.compare_digest(presented.encode(), expected.encode())
    ):
        raise HTTPException(status_code=403, detail="Forbidden")


def require_cron_oidc(
    authorization: str | None, *, audience: str | None, service_account: str | None
) -> None:
    """Require a signed Google ID token for this backend and the configured invoker.

    The backend is public. Neither Cloud Tasks headers nor an asserted email in an unverified
    token identify the caller. Fail closed if the audience or invoker has not been configured.
    """
    audience = (audience or "").rstrip("/")
    if not audience or not service_account:
        raise HTTPException(status_code=404, detail="Not found")
    scheme, _, bearer = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not bearer or any(c.isspace() for c in bearer):
        raise HTTPException(status_code=403, detail="Forbidden")
    try:
        # Google verifies the signature, expiry, audience and issuer. Bound the public-key
        # fetch rather than inheriting the transport's two-minute default.
        claims = id_token.verify_oauth2_token(  # type: ignore[no-untyped-call]
            bearer, partial(GoogleAuthRequest(), timeout=5), audience=audience
        )
    except (ValueError, google_auth_errors.GoogleAuthError) as exc:
        raise HTTPException(status_code=403, detail="Forbidden") from exc
    if (
        claims.get("iss") not in {"https://accounts.google.com", "accounts.google.com"}
        or claims.get("email") != service_account
        or claims.get("email_verified") is not True
    ):
        raise HTTPException(status_code=403, detail="Forbidden")
