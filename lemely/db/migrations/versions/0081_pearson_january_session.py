"""sessionmonth: add `january` for Pearson Edexcel's January series (launch lane L9a).

Revision ID: 0081_pearson_january_session
Revises: 0080_paper_selection
Create Date: 2026-12-08 00:00:00.000000

Pearson 4MA1 sat a January series up to January 2023, inside the 2019 window, and
``sessionmonth`` had no January. One enum value is added; no table, column or index changes.
Tier F/H and the regional R papers need no schema at all: they ride in ``papers.paper_variant``
by the convention in :mod:`lemely.db.pearson_paper`.

**Upgrade.** ``ALTER TYPE ... ADD VALUE IF NOT EXISTS``. It is transaction-safe from PostgreSQL 12
provided the new value is not *used* in the same transaction, and this migration only declares
it (the same shape as ``0019``, ``0039``, ``0054`` and ``0055``). ``IF NOT EXISTS`` makes a
re-run, and the upgrade after a downgrade, a no-op.

**Downgrade is asymmetric on purpose.** PostgreSQL has no ``ALTER TYPE ... DROP VALUE``, and
rebuilding the type would have to decide what to do with any row already holding ``january``.
Rewriting a January paper to another month would collide with that month's paper in
``uq_papers_identity`` and silently mislabel a real series, so the downgrade refuses instead:
it looks at every table column of type ``sessionmonth`` and raises, naming them, when any row
still holds ``january``. With none, it does nothing: the value stays in the type, which is
harmless because code that predates it never writes it and no row reads it. The next upgrade
finds it already there.

**Revision chain.** ``down_revision`` is ``0080_paper_selection``, develop's head when this was
re-parented (0076 and 0080 are on develop; 0077-0079 come with #444, which lands after this).
If develop's head moves again before this merges, it is a one-line ``down_revision`` change, no
schema change, or the single-head gate fails.

NEEDS USER APPROVAL before it runs against any shared database. Approved as decision 123.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0081_pearson_january_session"
down_revision = "0080_paper_selection"
branch_labels = None
depends_on = None

_VALUE = "january"

# Every base-table column typed `sessionmonth` in the current schema, found from the catalog so
# a column added after this migration was written cannot be missed.
_COLUMNS = sa.text(
    """
    SELECT c.relname AS table_name, a.attname AS column_name
    FROM pg_attribute a
    JOIN pg_class c ON c.oid = a.attrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_type t ON t.oid = a.atttypid
    WHERE t.typname = 'sessionmonth'
      AND c.relkind IN ('r', 'p')
      AND a.attnum > 0
      AND NOT a.attisdropped
      AND n.nspname = current_schema()
    ORDER BY c.relname, a.attname
    """
)


def upgrade() -> None:
    """Add the `january` value to the sessionmonth enum."""
    op.execute(f"ALTER TYPE sessionmonth ADD VALUE IF NOT EXISTS '{_VALUE}'")


def downgrade() -> None:
    """Refuse while any row holds `january`; otherwise leave the value in place (see module)."""
    bind = op.get_bind()
    quote = bind.dialect.identifier_preparer.quote
    holders: list[str] = []
    for table_name, column_name in bind.execute(_COLUMNS).all():
        table, column = quote(table_name), quote(column_name)
        # `_VALUE` is a module constant, not input, so it is inlined: the driver would bind a
        # parameter as text, and `sessionmonth = text` has no operator.
        found = bind.execute(
            sa.text(f"SELECT 1 FROM {table} WHERE {column} = '{_VALUE}' LIMIT 1")  # noqa: S608
        ).first()
        if found is not None:
            holders.append(f"{table_name}.{column_name}")
    if holders:
        msg = (
            "cannot downgrade 0081_pearson_january_session: rows still use the "
            f"'{_VALUE}' session month in {', '.join(holders)}. Delete or move them first; "
            "PostgreSQL cannot drop an enum value, so the value itself stays in the type."
        )
        raise RuntimeError(msg)
