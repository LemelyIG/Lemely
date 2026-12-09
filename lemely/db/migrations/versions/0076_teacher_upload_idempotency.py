"""``teacher_papers.idempotency_key``: dedupe a teacher's ``POST /papers/upload`` retries.

A teacher upload retried after a lost response (or replayed by a double tap) made a second
``teacher_papers`` row, a second stored scan and a second marking run. The web client now sends
an ``Idempotency-Key`` it generates per upload; the router looks the key up for the same
uploader before doing any work and returns the row it finds.

``ux_teacher_papers_uploader_idempotency`` closes the race a lookup alone cannot: two requests
with one key can both miss the lookup, but only one insert wins the index, and the loser's
``IntegrityError`` is resolved by ``TeacherPaperRepository.create`` to the winner's id. Unlike
``uploads.idempotency_key`` (0036) there is no 24 hour window: the key belongs to one upload for
as long as that paper is live, and a deleted paper frees it (the index skips deleted rows).

**Lock behaviour**, as 0075: ``ADD COLUMN`` of a nullable column with no default is a catalogue
change (no table rewrite) but takes ACCESS EXCLUSIVE on ``teacher_papers`` while the old revision
may be serving traffic, and ``CREATE UNIQUE INDEX`` blocks writes to the table while it builds
(every existing row has a NULL key, which the partial index skips, so the build reads the table
once and stores nothing). ``SET lock_timeout`` first makes a blocked statement fail fast and
retriably. ``env.py`` runs one ``alembic upgrade``/``downgrade`` in ONE transaction, so both
directions ``RESET lock_timeout`` before returning.

**Deploy order.** Migrations run before the new image rolls out; the old code never names the
column (its inserts leave it NULL), so it runs unchanged on the migrated table. ``downgrade``
drops the index and the column: roll the code back first, or a retried upload is no longer
deduplicated (it makes a second paper, as before this migration).

Revision ID: 0076_teacher_upload_idempotency
Revises: 0075_paper_retry_state
Create Date: 2026-12-08 00:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0076_teacher_upload_idempotency"
down_revision: str | Sequence[str] | None = "0075_paper_retry_state"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEX = "ux_teacher_papers_uploader_idempotency"


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("SET lock_timeout = '5s'")
    op.add_column(
        "teacher_papers", sa.Column("idempotency_key", sa.String(length=128), nullable=True)
    )
    op.create_index(
        INDEX,
        "teacher_papers",
        ["uploaded_by", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL AND deleted_at IS NULL"),
    )
    op.execute("RESET lock_timeout")


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("SET lock_timeout = '5s'")
    op.drop_index(INDEX, table_name="teacher_papers")
    op.drop_column("teacher_papers", "idempotency_key")
    op.execute("RESET lock_timeout")
