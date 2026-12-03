"""Authentication checks for scheduled internal endpoints."""

from __future__ import annotations

import hmac
from functools import partial
from typing import TYPE_CHECKING, Annotated

import structlog
from fastapi import Depends, Header, HTTPException
from google.auth import exceptions as google_auth_errors
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import id_token

from lemely.runtime.config import Settings  # noqa: TC001 - FastAPI resolves it at runtime
from lemely.web.deps import get_settings

if TYPE_CHECKING:
    from pydantic import SecretStr

log = structlog.get_logger(__name__)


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


def _refused(reason: str, **context: object) -> HTTPException:
    """The 403 for a bad token, with the reason in the log (never the token itself)."""
    log.warning("cron_oidc_refused", reason=reason, **context)
    return HTTPException(status_code=403, detail="Forbidden")


def require_cron_oidc(
    authorization: str | None, *, audience: str | None, service_account: str | None
) -> None:
    """Require a signed Google ID token for this backend and the configured invoker.

    The backend is public. Neither Cloud Tasks headers nor an asserted email in an unverified
    token identify the caller. Fail closed if the audience or invoker has not been configured.
    Google's public keys being unreachable says nothing about the caller: 503, so it retries.
    """
    audience = (audience or "").rstrip("/")
    if not audience or not service_account:
        raise HTTPException(status_code=404, detail="Not found")
    scheme, _, bearer = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not bearer or any(c.isspace() for c in bearer):
        raise _refused("no_bearer_token")
    try:
        # Google verifies the signature, expiry, audience and issuer. Bound the public-key
        # fetch rather than inheriting the transport's two-minute default.
        claims = id_token.verify_oauth2_token(  # type: ignore[no-untyped-call]
            bearer, partial(GoogleAuthRequest(), timeout=5), audience=audience
        )
    except google_auth_errors.TransportError as exc:
        log.warning("cron_oidc_keys_unreachable")
        raise HTTPException(status_code=503, detail="Service unavailable") from exc
    except (ValueError, google_auth_errors.GoogleAuthError) as exc:
        # The type only: some of these messages quote the token.
        raise _refused(
            "invalid_token", error_type=type(exc).__name__, expected_audience=audience
        ) from exc
    if (
        claims.get("iss") not in {"https://accounts.google.com", "accounts.google.com"}
        or claims.get("email") != service_account
        or claims.get("email_verified") is not True
    ):
        raise _refused("wrong_caller", email=claims.get("email"), expected=service_account)


def require_scheduler_oidc(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """Refuse unless the caller sent a Google ID token for this backend from the invoker.

    The one dependency that reads a scheduled route's ``Authorization`` header, and it returns
    nothing: the raw bearer never leaves this module, so no route can decode it its own way. What
    it verifies is a token for the invoker service account, never one of Lemely's user tokens.
    Declare it after the route's secret check, so an unauthenticated caller costs no key fetch.
    """
    require_cron_oidc(
        authorization,
        audience=settings.tasks.backend_url,
        service_account=settings.tasks.invoker_service_account,
    )
