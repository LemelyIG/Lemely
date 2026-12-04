"""quiz submissions: the admin retry that owns the marking claim.

Revision ID: 0067_quiz_retry_claim
Revises: 0066_quiz_submitted_index
Create Date: 2026-12-04 00:00:00.000000

One nullable column, ``quiz_submissions.marking_retry_audit_id``: the ``admin_audit_log`` row of
the admin "Retry marking" that holds the submission's current marking claim, NULL for any other
claim. Every claim write sets it (``quiz_marking_repo._claim_stmt``), so it travels with the
claim, and the stuck-marking sweep and ordinary recovery leave a lapsed claim it marks to a
person: one confirmed retry is at most one paid run. It replaces inferring the owner from audit
row times, which a second retry's cancelled request could confuse.

**No foreign key.** The purge deletes a purged admin's audit rows (``admin_user_id`` is NOT NULL
RESTRICT). A foreign key would have the purge clear the marker, silently letting recovery start
a paid run nobody confirmed, and every audit-row delete would check ``quiz_submissions`` through
a column with no index. The only writer stores the id of the audit row it inserts in the same
transaction; a dangling id still reads as "a retry owns it", the safe side.

**Lock behaviour**, as 0058: ``ADD COLUMN`` of a nullable column with no default is a catalogue
change (no table rewrite) but takes ACCESS EXCLUSIVE on ``quiz_submissions`` while the old
revision may be serving traffic, so ``SET lock_timeout`` first makes a blocked statement fail
fast and retriably. ``env.py`` runs one ``alembic upgrade``/``downgrade`` in ONE transaction, so
both directions ``RESET lock_timeout`` before returning.

**Deploy order.** Migrations run before the new image rolls out; the old code never names the
column (inserts leave it NULL), so it runs unchanged on the migrated table. ``downgrade`` drops
the column: after it, code that writes the marker cannot run, so roll the code back first.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0067_quiz_retry_claim"
down_revision: str | Sequence[str] | None = "0066_quiz_submitted_index"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s'")
    op.add_column(
        "quiz_submissions",
        sa.Column("marking_retry_audit_id", UUID(as_uuid=True), nullable=True),
    )
    op.execute("RESET lock_timeout")


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s'")
    op.drop_column("quiz_submissions", "marking_retry_audit_id")
    op.execute("RESET lock_timeout")
