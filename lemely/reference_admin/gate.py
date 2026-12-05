"""Where reference data may be written: staging (D1), and production only by release (R1).

Both gates fail closed. The environment must name the place *and* the Cloud Run service name
must agree: an unset, misspelt or contradictory configuration is read only. The release gate also
refuses an unset ``K_SERVICE``, so a laptop pointed at production cannot commit a release.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from lemely.runtime.config import Settings

STAGING_SERVICE: Final = "lemely-backend-staging"
PRODUCTION_SERVICE: Final = "lemely-backend-production"


def reference_writable(settings: Settings, k_service: str | None) -> bool:
    """Whether this process may write reference data; ``k_service`` is ``K_SERVICE``."""
    return settings.environment == "staging" and k_service in (None, STAGING_SERVICE)


def release_writable(settings: Settings, k_service: str | None) -> bool:
    """Whether this process may receive and commit a release; ``k_service`` is ``K_SERVICE``."""
    return settings.environment == "production" and k_service == PRODUCTION_SERVICE
