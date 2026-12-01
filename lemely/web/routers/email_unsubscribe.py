"""``POST /api/email/unsubscribe``: the public one-click opt-out of a parent instant email.

Public on purpose (the reader of an email may be signed out), so the signed token is the whole
credential: it names one parent and one kind (:mod:`lemely.web.unsubscribe_token`). The route is

* **POST only.** A mail scanner or link preview that fetches the page URL never reaches the API,
  and a ``GET`` here is 405, so nothing is switched off by a prefetch.
* **Idempotent.** Switching an already-off flag off is the same 204.
* **One answer for every failure.** A forged, tampered, empty or wrong-secret token is the same
  400 body, so the route says nothing about why.
* **Throttled per caller**, like the other public routes (:func:`lemely.web.edge.edge_caller`).
* **Body-limited** (:data:`BODY_LIMITED_PATHS`, enforced in ``create_app``), and the body is
  parsed here, not by FastAPI, so a non-JSON, empty or wrongly typed body is the same 400 too.
* **204 for a user who is gone**: nothing is left to switch off.
"""

from __future__ import annotations

import time
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.exc import IntegrityError
from starlette.concurrency import run_in_threadpool

from lemely.db.parent_instant_email_repo import ParentInstantEmailService  # noqa: TC001
from lemely.runtime.config import Settings  # noqa: TC001 - FastAPI resolves it at runtime
from lemely.web.deps import get_parent_instant_email_service, get_settings
from lemely.web.edge import EdgeCaller, edge_caller, rate_limit_key
from lemely.web.ratelimit import SlidingWindowLimiter
from lemely.web.unsubscribe_token import verify_unsubscribe_token

router = APIRouter(prefix="/api")

#: SQLSTATE of a foreign-key violation: the parent's row is gone.
_FOREIGN_KEY_VIOLATION = "23503"

#: The one body every refusal carries.
INVALID_DETAIL = "This link is not valid."

_PER_CLIENT_LIMIT = 20
_PER_CLIENT_WINDOW_SECONDS = 600.0
_MAX_TOKEN_CHARS = 512


#: Paths whose request body is size-capped (see ``BodyLimitMiddleware`` in ``create_app``).
BODY_LIMITED_PATHS = frozenset({"/api/email/unsubscribe"})


async def _token_from(request: Request) -> str:
    """The ``token`` string in the JSON body, or ``""`` for any body that does not carry one."""
    try:
        body = await request.json()
    except ValueError:
        return ""
    token = body.get("token") if isinstance(body, dict) else None
    return token.strip() if isinstance(token, str) else ""


@lru_cache(maxsize=1)
def get_unsubscribe_limiter() -> SlidingWindowLimiter:
    """The process-wide per-caller limiter for this route."""
    return SlidingWindowLimiter(
        limit=_PER_CLIENT_LIMIT,
        window_seconds=_PER_CLIENT_WINDOW_SECONDS,
        clock=time.monotonic,
    )


@router.post("/email/unsubscribe", status_code=204)
async def unsubscribe(
    request: Request,
    caller: Annotated[EdgeCaller, Depends(edge_caller)],
    settings: Annotated[Settings, Depends(get_settings)],
    flags: Annotated[ParentInstantEmailService, Depends(get_parent_instant_email_service)],
    limiter: Annotated[SlidingWindowLimiter, Depends(get_unsubscribe_limiter)],
) -> Response:
    """Switch off the one flag the token names. 204 when done, 400 for any invalid token."""
    key = rate_limit_key(caller.ip)
    if not limiter.allow(key):
        retry_after = limiter.retry_after(key)
        raise HTTPException(
            status_code=429,
            detail=f"Too many requests; retry in {retry_after}s.",
            headers={"Retry-After": str(retry_after)},
        )
    token = await _token_from(request)
    verified = (
        None
        if not token or len(token) > _MAX_TOKEN_CHARS
        else verify_unsubscribe_token(token, settings.supabase.jwt_secret.get_secret_value())
    )
    if verified is None:
        raise HTTPException(status_code=400, detail=INVALID_DETAIL)
    parent_id, kind = verified
    try:
        await run_in_threadpool(flags.set_flag, parent_id, kind, False)
    except IntegrityError as exc:
        # A valid token for a user who has since been deleted: nothing left to switch off. That
        # is the foreign key and nothing else; any other constraint is a failed opt-out.
        if getattr(exc.orig, "sqlstate", None) != _FOREIGN_KEY_VIOLATION:
            raise
    return Response(status_code=204)


__all__ = ["BODY_LIMITED_PATHS", "INVALID_DETAIL", "router"]
