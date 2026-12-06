"""Join the billing and parent instant-email migration branches.

The parent revisions change disjoint schema. Keep both revision IDs so a
database already on either branch can upgrade to the combined head.

Revision ID: 0066_merge_billing_parent_email
Revises: 0065_merge_reference_billing, 0065_merge_parent_email_ref
"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0066_merge_billing_parent_email"
down_revision: str | Sequence[str] | None = (
    "0065_merge_reference_billing",
    "0065_merge_parent_email_ref",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Merge the two heads without changing schema."""


def downgrade() -> None:
    """Split back into the two parent heads without changing schema."""
