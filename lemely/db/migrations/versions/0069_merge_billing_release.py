"""Join the billing and reference release migration heads."""

from collections.abc import Sequence

revision: str = "0069_merge_billing_release"
down_revision: str | Sequence[str] | None = (
    "0066_merge_billing_parent_email",
    "0068_reference_release",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
