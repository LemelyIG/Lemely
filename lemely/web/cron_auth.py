"""Shared-secret check for scheduler-triggered internal endpoints."""

from __future__ import annotations

import hmac
from typing import TYPE_CHECKING

from fastapi import HTTPException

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
