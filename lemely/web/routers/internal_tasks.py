"""Cloud Tasks handlers, mounted only on the lemely-worker service.

Every route here: (1) is reached only through Cloud Run IAM (the worker service is
``--no-allow-unauthenticated``; the task carries an OIDC token), (2) checks ``X-Cron-Secret``,
(3) claims its job in the database before any paid call, and (4) answers 200 whatever the job's
outcome (the outcome is recorded on the job's own row). A non-2xx answer makes Cloud Tasks
retry, which is only safe for a delivery that never reached the claim.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Request

from lemely.runtime.config import Settings  # noqa: TC001 - FastAPI resolves it at runtime
from lemely.web.cron_auth import require_cron_secret
from lemely.web.deps import get_settings
from lemely.web.tasks import TASK_RETRY_HEADER

# Cloud Tasks retries a handful of times; a longer number is junk, and int() on thousands of
# digits raises.
_MAX_RETRY_DIGITS = 6


def require_task_secret(
    settings: Annotated[Settings, Depends(get_settings)],
    x_cron_secret: Annotated[str | None, Header()] = None,
) -> None:
    """Refuse unless the task carried the configured secret (unset secret: 404)."""
    require_cron_secret(settings.tasks.secret, x_cron_secret)


def delivery_count(request: Request) -> int:
    """How many times Cloud Tasks has retried this task; 0 when absent or not a plain number."""
    raw = request.headers.get(TASK_RETRY_HEADER, "0")
    if len(raw) > _MAX_RETRY_DIGITS or not (raw.isascii() and raw.isdigit()):
        return 0
    return int(raw)


router = APIRouter(
    prefix="/api/internal/tasks",
    include_in_schema=False,
    dependencies=[Depends(require_task_secret)],
)


@router.post("/ping")
def ping() -> dict[str, str]:
    """Health route for deploy smoke checks."""
    return {"outcome": "ok"}
