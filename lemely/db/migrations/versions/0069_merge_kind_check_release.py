"""Join the parent kind CHECK rename and the reference release migration heads."""

from __future__ import annotations

revision = "0069_merge_kind_check_release"
down_revision = ("0066_parent_kind_check_name", "0068_reference_release")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Both parents already apply their schema changes."""


def downgrade() -> None:
    """The join revision has no schema changes to reverse."""
