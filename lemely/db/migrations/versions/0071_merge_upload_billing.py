"""Join the bulk upload and billing Alembic heads."""

from collections.abc import Sequence

revision: str = "0071_merge_upload_billing"
down_revision: str | Sequence[str] | None = (
    "0066_merge_upload_parent_email",
    "0070_merge_billing_kind_check",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Both parents already apply their schema changes."""


def downgrade() -> None:
    """The join revision has no schema changes to reverse."""
