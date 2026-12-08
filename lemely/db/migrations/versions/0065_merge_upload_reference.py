"""Join the bulk upload and reference admin Alembic heads.

The bulk upload branch changes marking and teacher upload tables. The reference
admin branch adds corpus and reference data tables and changes catalogue rows.
Keep both revision histories intact so databases on either head can upgrade.

Revision ID: 0065_merge_upload_reference
Revises: 0064_bulk_upload_link, 0064_reference_admin
"""

from __future__ import annotations

from collections.abc import Sequence

revision: str = "0065_merge_upload_reference"
down_revision: str | Sequence[str] | None = ("0064_bulk_upload_link", "0064_reference_admin")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Join the two branches without changing the schema."""


def downgrade() -> None:
    """Split the revision history without changing the schema."""
