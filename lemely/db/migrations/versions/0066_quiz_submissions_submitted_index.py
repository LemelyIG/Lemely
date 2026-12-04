"""quiz submissions: partial index on submitted rows.

Revision ID: 0066_quiz_submitted_index
Revises: 0065_merge_parent_email_ref
Create Date: 2026-12-04 00:00:00.000000

One index, ``ix_quiz_submissions_submitted`` on ``quiz_submissions (submitted_at, id) WHERE
status = 'submitted'``. The admin console's marking attention list and the stuck-marking sweep
read only submitted, unmarked rows, ordered by ``submitted_at``; before this they walked the
whole ``ix_quiz_submissions_status`` index (``assignment_id`` leads it) or the table. Submitted
rows are only the ones still being marked, so the index stays small however many quizzes are
marked.

``quiz_submissions`` is live, so the build is ``CREATE INDEX CONCURRENTLY`` (writes are not
blocked). That cannot run in a transaction and ``env.py`` runs one ``alembic upgrade`` in ONE
transaction, so it runs in ``autocommit_block``, which commits that transaction first, and with
it every earlier revision applied in the same run: a base-to-head upgrade that fails after this
point stops here, not at base. Re-running is safe. A concurrent build that failed half-way leaves
an INVALID index under the name, which ``IF NOT EXISTS`` alone would keep, so an invalid one is
dropped and built again. ``downgrade`` drops it the same way.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0066_quiz_submitted_index"
down_revision: str | Sequence[str] | None = "0065_merge_parent_email_ref"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "ix_quiz_submissions_submitted"


def upgrade() -> None:
    with op.get_context().autocommit_block():
        invalid = op.get_bind().scalar(
            sa.text(
                "SELECT NOT i.indisvalid FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = :name"
            ),
            {"name": INDEX},
        )
        if invalid:
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
        op.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {INDEX} "
            "ON quiz_submissions (submitted_at, id) WHERE status = 'submitted'"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {INDEX}")
