"""teacher papers: the retired student copy and the re-opened cover read.

Revision ID: 0075_paper_retry_state
Revises: 0074_merge_upload_develop
Create Date: 2026-12-07 00:00:00.000000

Three nullable columns on ``teacher_papers``, all NULL for every existing row (no backfill), added
for the two PR #385 review items that needed persisted state:

* ``retired_attempt_id`` (uuid): when a restore falls back to bringing the paper back without its
  released student copy, the attempt the paper's own delete retired. The next sync reinstates that
  attempt (its overrides, reviews and open items) while the student and the stored report are
  unchanged; any change leaves it retired and clears the column. **No foreign key**, as 0067: it
  would add a SHARE ROW EXCLUSIVE lock on ``attempts``, and an unindexed cascade check on every
  attempt delete. A dangling id is read as "no copy to reinstate".
* ``retired_report_digest`` (varchar(64)): a digest of the stored report at retirement, checked
  before reinstating the reference even if an older revision later writes the report.
* ``cover_read_started_at`` (timestamptz): when a failed cover read was re-opened for a retry,
  cleared when the read concludes. It lets readers tell a read in progress from an unread cover
  whatever the paper's grading status, and lets the read time out: past the stale window the
  worker is presumed lost and the teacher may retry again.

**Lock behaviour**, as 0067: ``ADD COLUMN`` of a nullable column with no default is a catalogue
change (no table rewrite) but takes ACCESS EXCLUSIVE on ``teacher_papers`` while the old revision
may be serving traffic, so ``SET lock_timeout`` first makes a blocked statement fail fast and
retriably. ``env.py`` runs one ``alembic upgrade``/``downgrade`` in ONE transaction, so both
directions ``RESET lock_timeout`` before returning.

**Deploy order.** Migrations run before the new image rolls out; the old code never names these
columns (inserts leave them NULL), so it runs unchanged on the migrated table. ``downgrade`` drops
all three columns: roll the code back first, or a retained reference and a pending retry marker are
lost (the paper then reads as before: the copy is rewritten from the stored report, an unread
cover reads ``no_name`` until retried).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0075_paper_retry_state"
down_revision: str | Sequence[str] | None = "0074_merge_upload_develop"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s'")
    op.add_column(
        "teacher_papers", sa.Column("retired_attempt_id", UUID(as_uuid=True), nullable=True)
    )
    op.add_column(
        "teacher_papers", sa.Column("retired_report_digest", sa.String(64), nullable=True)
    )
    op.add_column(
        "teacher_papers",
        sa.Column("cover_read_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute("RESET lock_timeout")


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s'")
    op.drop_column("teacher_papers", "cover_read_started_at")
    op.drop_column("teacher_papers", "retired_report_digest")
    op.drop_column("teacher_papers", "retired_attempt_id")
    op.execute("RESET lock_timeout")
