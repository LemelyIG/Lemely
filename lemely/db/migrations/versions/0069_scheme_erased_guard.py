"""Prevent new generation references to erased private scheme copies.

Revision ID: 0069_scheme_erased_guard
Revises: 0068_scheme_unused_since

The foreign key's KEY SHARE lock does not conflict with the eraser's NO KEY UPDATE.
The trigger takes SHARE on the copy, so an insert or pointer change waits for an
in-flight erase and rechecks its outcome. In the opposite order the eraser's
SKIP LOCKED skips the copy until the generation commits, then its existing
reference recheck protects the copy. Existing pointers remain writable; there
is no backfill or validation of historical rows. Downgrade removes the guard.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0069_scheme_erased_guard"
down_revision: str | Sequence[str] | None = "0068_scheme_unused_since"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.get_bind().execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    op.execute("""
        CREATE FUNCTION marking_generations_refuse_erased_scheme() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE erased boolean;
        BEGIN
            IF NEW.scheme_version_id IS NULL THEN
                RETURN NEW;
            END IF;
            IF TG_OP = 'UPDATE' AND NEW.scheme_version_id IS NOT DISTINCT FROM OLD.scheme_version_id THEN
                RETURN NEW;
            END IF;
            SELECT scheme IS NULL INTO erased
            FROM upload_scheme_versions WHERE id = NEW.scheme_version_id FOR SHARE;
            IF FOUND AND erased THEN
                RAISE EXCEPTION 'the scheme copy was erased'
                    USING ERRCODE = '23514',
                          CONSTRAINT = 'ck_marking_generations_scheme_not_erased';
            END IF;
            RETURN NEW;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER trg_marking_generations_refuse_erased_scheme
        AFTER INSERT OR UPDATE OF scheme_version_id ON marking_generations
        FOR EACH ROW EXECUTE FUNCTION marking_generations_refuse_erased_scheme()
    """)
    op.execute("RESET lock_timeout")


def downgrade() -> None:
    op.get_bind().execute(sa.text("SET LOCAL lock_timeout = '5s'"))
    op.execute("DROP TRIGGER trg_marking_generations_refuse_erased_scheme ON marking_generations")
    op.execute("DROP FUNCTION marking_generations_refuse_erased_scheme()")
    op.execute("RESET lock_timeout")
