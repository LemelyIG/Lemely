"""Join the upload lane and develop's migration heads.

Parents: ``0071_merge_upload_billing`` (the redesign L6 upload lane) and
``0073_merge_run_claim_practice`` (develop's head: the student marking run claim token, practice
states and reference automation). Each already applies its own schema changes.
"""

from collections.abc import Sequence

revision: str = "0074_merge_upload_develop"
down_revision: str | Sequence[str] | None = (
    "0071_merge_upload_billing",
    "0073_merge_run_claim_practice",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Both parents already apply their schema changes."""


def downgrade() -> None:
    """The join revision has no schema changes to reverse."""
