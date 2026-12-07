"""Join 0071_upload_run_claim and 0072_merge_practice_automation, the two migration heads.

Merging PR #418 added 0071_upload_run_claim and merging PR #386 added
0072_merge_practice_automation; nothing joined them, so `alembic upgrade head`
failed. This revision joins the two heads.
"""

from collections.abc import Sequence

revision: str = "0073_merge_run_claim_practice"
down_revision: str | Sequence[str] | None = (
    "0071_upload_run_claim",
    "0072_merge_practice_automation",
)
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Both parents already apply their schema changes."""


def downgrade() -> None:
    """The join revision has no schema changes to reverse."""
