"""Join 0071_merge_practice_states and 0071_reference_automation, the two migration heads."""

from collections.abc import Sequence

revision: str = "0072_merge_practice_automation"
down_revision: str | Sequence[str] | None = (
    "0071_merge_practice_states",
    "0071_reference_automation",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Both parents already apply their schema changes."""


def downgrade() -> None:
    """The join revision has no schema changes to reverse."""
