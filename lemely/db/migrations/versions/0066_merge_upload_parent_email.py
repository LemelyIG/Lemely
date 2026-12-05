"""Join the bulk upload and parent email Alembic heads.

The bulk upload branch (merged with reference admin in 0065_merge_upload_reference)
and the parent email branch (merged with reference admin in
0065_merge_parent_email_ref) each carry their own schema changes. Keep both
revision histories intact so databases on either head can upgrade.

Revision ID: 0066_merge_upload_parent_email
Revises: 0065_merge_upload_reference, 0065_merge_parent_email_ref
"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0066_merge_upload_parent_email"
down_revision: str | Sequence[str] | None = (
    "0065_merge_upload_reference",
    "0065_merge_parent_email_ref",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Join the two branches without changing the schema."""


def downgrade() -> None:
    """Split the revision history without changing the schema."""
