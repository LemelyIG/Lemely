"""Join the billing release and parent kind CHECK migration heads."""

from collections.abc import Sequence

revision: str = "0070_merge_billing_kind_check"
down_revision: str | Sequence[str] | None = (
    "0069_merge_billing_release",
    "0069_merge_kind_check_release",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Both parents already apply their schema changes."""


def downgrade() -> None:
    """The join revision has no schema changes to reverse."""
