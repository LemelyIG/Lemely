"""The retention clock of a private mark scheme (missing pages; owner decision of 2026-12-04).

Revision ID: 0078_scheme_unused_since
Revises: 0077_missing_pages_storage

One nullable column on ``upload_scheme_versions``: ``unused_since``, the moment the version stopped
being referenced by any live, draft, current or replaced generation or publication. Work the drain
withdraws leaves a private scheme copy that nothing live uses; the owner decided it is kept thirty
days and then erased by a scheduled job. Nothing recorded *when* work was withdrawn
(``marking_generations.finished_at`` is ``COALESCE``d by the drain and ``retired_at`` is never
written), so the clock is its own column. ``NULL`` means the clock is not running.

A partial index (``unused_since IS NOT NULL AND scheme IS NOT NULL``) is the erase job's work list:
copies whose clock is running and which still hold a scheme. It stays small however many copies
have been erased.

Backfill. Nothing wrote the table before this migration (no claim path exists), so in practice no
row predates the column. A database that does hold rows, or one that went down and up again (the
downgrade drops the clock), would otherwise keep copies that no job ever erases, so upgrade starts
the clock at the migration's time on every copy that holds a scheme and that nothing live uses.
That gives them at least the full thirty days from now.

Locks. ``ADD COLUMN`` and ``CREATE INDEX`` take locks on ``upload_scheme_versions``; ``SET LOCAL
lock_timeout`` makes a held lock fail the migration, and with it the transaction, in five seconds
instead of queueing every writer behind it; re-running is safe. Both directions ``RESET
lock_timeout`` at the end, because ``env.py`` shares one transaction across the migrations of an
invocation.

Downgrade drops the index and the column. The design's rollback never downgrades; it exists for the
migration tests and for a database that has not used the feature.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0078_scheme_unused_since"
down_revision: str | Sequence[str] | None = "0077_missing_pages_storage"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "upload_scheme_versions"
INDEX = "ix_upload_scheme_versions_unused_since"

# Frozen with this migration: the states that count as live, and a publication that still stands.
BACKFILL = """
UPDATE upload_scheme_versions v
SET unused_since = now()
WHERE v.scheme IS NOT NULL AND v.unused_since IS NULL
  AND NOT EXISTS (
      SELECT 1 FROM marking_generations g
      WHERE g.scheme_version_id = v.id
        AND (
            g.state IN ('claimed','draft','current','replaced')
            OR EXISTS (
                SELECT 1 FROM result_publications p
                WHERE p.generation_id = g.id
                  AND (p.retired_at IS NULL OR p.retire_reason = 'delete')
            )
        )
  )
"""


def upgrade() -> None:
    """Upgrade schema."""
    connection = op.get_bind()
    connection.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    op.add_column(TABLE, sa.Column("unused_since", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        INDEX,
        TABLE,
        ["unused_since"],
        postgresql_where=sa.text("unused_since IS NOT NULL AND scheme IS NOT NULL"),
    )
    op.execute(BACKFILL)
    op.execute("RESET lock_timeout")


def downgrade() -> None:
    """Downgrade schema."""
    connection = op.get_bind()
    connection.execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_column(TABLE, "unused_since")
    op.execute("RESET lock_timeout")
