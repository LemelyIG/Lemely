"""Join the reference-admin and billing usage-job migration branches.

The parent revisions change disjoint schema. Keep both revision IDs so a
database already on either branch can upgrade to the combined head.

Revision ID: 0065_merge_reference_billing
Revises: 0064_reference_admin, 0064_usage_job_close_once
"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0065_merge_reference_billing"
down_revision: str | Sequence[str] | None = (
    "0064_reference_admin",
    "0064_usage_job_close_once",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Merge the two heads without changing schema."""


def downgrade() -> None:
    """Split back into the two parent heads without changing schema."""
