"""Join the practice question states migration and the billing/parent migration heads."""

from collections.abc import Sequence

revision: str = "0071_merge_practice_states"
down_revision: str | Sequence[str] | None = (
    "0062_practice_question_states",
    "0070_merge_billing_kind_check",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Both parents already apply their schema changes."""


def downgrade() -> None:
    """The join revision has no schema changes to reverse."""
