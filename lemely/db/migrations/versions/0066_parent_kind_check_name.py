"""parent instant email prefs: rename the kind CHECK constraint (lane L11).

Revision ID: 0066_parent_kind_check_name
Revises: 0065_merge_parent_email_ref
Create Date: 2026-12-04 00:00:00.000000

0062 created the kind CHECK as ``ck_parent_instant_kind``, which the naming convention
expands to ``ck_parent_instant_email_prefs_ck_parent_instant_kind``. The model names it
``kind``, which expands to ``ck_parent_instant_email_prefs_kind``. 0062 is already merged
and applied, so it is left untouched and this revision brings every database to the model's
name. The current name is looked up in ``pg_constraint`` rather than assumed, so the rename
works whatever name a database holds. Metadata-only; no rows change. Downgrade restores the
name 0062 created.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0066_parent_kind_check_name"
down_revision: str | Sequence[str] | None = "0065_merge_parent_email_ref"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "parent_instant_email_prefs"
NEW_NAME = "ck_parent_instant_email_prefs_kind"
OLD_NAME = "ck_parent_instant_email_prefs_ck_parent_instant_kind"

_KIND_CHECK_NAMES = sa.text(
    "SELECT conname FROM pg_constraint "
    "WHERE conrelid = to_regclass(:t) AND contype = 'c' "
    "AND pg_get_constraintdef(oid) LIKE '%paper_marked%' ORDER BY conname"
)


def _rename_check(target: str) -> None:
    """Rename the kind CHECK constraint to ``target``, whatever it is called now.

    Looked up in ``pg_constraint`` by what it checks, so a database holding any name
    ends up with ``target``; a no-op when it already has it.
    """
    bind = op.get_bind()
    quote = bind.dialect.identifier_preparer.quote
    names = list(bind.execute(_KIND_CHECK_NAMES, {"t": TABLE}).scalars())
    if target in names:
        return
    for name in names:
        op.execute(f"ALTER TABLE {quote(TABLE)} RENAME CONSTRAINT {quote(name)} TO {quote(target)}")


def upgrade() -> None:
    _rename_check(NEW_NAME)


def downgrade() -> None:
    _rename_check(OLD_NAME)
