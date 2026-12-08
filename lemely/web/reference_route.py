"""The route class of the reference console (``/api/admin/reference``).

Every answer, error or not, is ``Cache-Control: private, no-store``, and every
refusal is ``{"detail": {"code": ..., ...}}``. No answer and no log line
carries database text, SQL or a request payload: an unexpected error is logged
by type and SQLSTATE only and answered ``500 {"code": "internal"}``.

A busy database (lock or statement timeout, deadlock, serialization failure,
transaction or idle timeout, pool exhausted) is ``busy_retry``: **503** in the
production service, where releases run under the request budget, **409** elsewhere
(phase 2's staging contract).
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Final

import structlog
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException

from lemely.reference_admin.errors import AdminError
from lemely.reference_admin.gate import PRODUCTION_SERVICE
from lemely.reference_admin.types import Issue
from lemely.runtime.errors import ExternalServiceError

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

    from fastapi import Request, Response

log = structlog.get_logger(__name__)

NO_STORE: Final = "private, no-store"
#: Lock timeout, deadlock, serialization failure, statement cancelled,
#: idle-in-transaction timeout, transaction timeout.
_BUSY: Final = frozenset({"55P03", "40P01", "40001", "57014", "25P03", "25P04"})
_LOCATIONS: Final = frozenset({"body", "query", "path", "header", "cookie"})


def refusal(code: str, status: int, **detail: object) -> JSONResponse:
    return JSONResponse({"detail": {"code": code, **detail}}, status_code=status)


def validation_issues(errors: object) -> list[Issue]:
    """Pydantic errors as issues: where and what, never the input."""
    issues: list[Issue] = []
    for error in errors if isinstance(errors, list) else []:
        loc = [str(p) for p in error.get("loc", ())]
        if loc and loc[0] in _LOCATIONS:
            loc = loc[1:]
        # Some messages quote part of the input; these say what was expected instead.
        message = _MESSAGES.get(str(error.get("type")), str(error.get("msg", "Invalid value.")))
        issues.append(Issue(None, ".".join(loc) or None, message))
    return issues


_MESSAGES: Final = {
    "uuid_parsing": "Input should be a valid UUID.",
    "uuid_type": "Input should be a valid UUID.",
}


def _sqlstate(exc: BaseException) -> str | None:
    state: object = getattr(getattr(exc, "orig", None), "sqlstate", None)
    return state if isinstance(state, str) else None


def _answer(request: Request, exc: Exception) -> JSONResponse:
    if isinstance(exc, AdminError):
        return JSONResponse({"detail": exc.detail}, status_code=exc.status)
    if isinstance(exc, HTTPException):
        return JSONResponse(
            {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
        )
    if isinstance(exc, RequestValidationError):
        issues = [vars(i) for i in validation_issues(exc.errors())]
        return refusal("invalid", 422, issues=issues)
    route = getattr(request.scope.get("route"), "path", None)
    if isinstance(exc, PoolTimeoutError) or _sqlstate(exc) in _BUSY:
        log.warning("reference_admin_busy", route=route, sqlstate=_sqlstate(exc))
        production = os.environ.get("K_SERVICE") == PRODUCTION_SERVICE
        return refusal("busy_retry", 503 if production else 409)
    log.error(
        "reference_admin_failed",
        route=route,
        error=type(exc).__name__,
        sqlstate=_sqlstate(exc) if isinstance(exc, SQLAlchemyError) else None,
    )
    if isinstance(exc, ExternalServiceError):
        return refusal("unavailable", 503)
    return refusal("internal", 500)


class ReferenceRoute(APIRoute):
    """Render every outcome of a reference route as the console's contract."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[object, object, Response]]:
        handler = super().get_route_handler()

        async def contract(request: Request) -> Response:
            try:
                response = await handler(request)
            except Exception as exc:
                response = _answer(request, exc)
            response.headers["Cache-Control"] = NO_STORE
            return response

        return contract
