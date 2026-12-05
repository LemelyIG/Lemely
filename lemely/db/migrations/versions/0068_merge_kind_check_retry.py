"""Join the parent kind CHECK rename and the quiz retry claim migration heads."""

from __future__ import annotations

revision = "0068_merge_kind_check_retry"
down_revision = ("0066_parent_kind_check_name", "0067_quiz_retry_claim")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Both parents already apply their schema changes."""


def downgrade() -> None:
    """The join revision has no schema changes to reverse."""
