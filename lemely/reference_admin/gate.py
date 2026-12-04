"""Where reference data may be written: staging, and nowhere else (D1).

Fails closed. The environment must say ``staging`` *and* the Cloud Run service
name, when there is one, must agree: an unset, misspelt or contradictory
configuration is read only.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from lemely.runtime.config import Settings

STAGING_SERVICE: Final = "lemely-backend-staging"


def reference_writable(settings: Settings, k_service: str | None) -> bool:
    """Whether this process may write reference data; ``k_service`` is ``K_SERVICE``."""
    return settings.environment == "staging" and k_service in (None, STAGING_SERVICE)
