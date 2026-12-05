"""Join the parent email preferences and reference admin migration heads."""

from __future__ import annotations

revision = "0065_merge_parent_email_ref"
down_revision = ("0062_parent_instant_email_prefs", "0064_reference_admin")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Both parents already apply their schema changes."""


def downgrade() -> None:
    """The join revision has no schema changes to reverse."""
