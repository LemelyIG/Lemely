"""paper selection: keep which optional questions count towards a paper total.

Revision ID: 0080_paper_selection
Revises: 0076_teacher_upload_idempotency
Create Date: 2026-12-08 00:00:00.000000

Two columns, for papers whose candidate may leave questions out (5070 Paper 2 until 2022:
Section B, answer three of four, and the best three count):

* ``attempts.selection_snapshot`` (jsonb, NULL): the optional-section rubric and the marked
  leaves of every question, kept so a teacher review or a self-mark can choose the counted
  questions again after a mark changes. NULL for every existing attempt and for every paper
  where all questions count.
* ``question_results.not_counted`` (boolean, NOT NULL, default false): the question is
  optional and the candidate's better questions count instead. Its marks stay on the row.
  Every existing row reads ``false``.

No backfill: attempts marked before this migration have no optional papers on record.

**Lock behaviour**, as 0075: ``ADD COLUMN`` takes ACCESS EXCLUSIVE on the table while the old
revision may be serving traffic, so ``SET lock_timeout`` first makes a blocked statement fail
fast and retriably. The boolean's default is a constant, so Postgres adds it without
rewriting ``question_results``. ``env.py`` runs one ``alembic upgrade``/``downgrade`` in ONE
transaction, so both directions ``RESET lock_timeout`` before returning.

**Deploy order.** Migrations run before the new image rolls out; the old code never names
these columns (inserts leave the defaults), so it runs unchanged on the migrated tables.
``downgrade`` drops both columns: roll the code back first. Totals already stored on
attempts stay as they are; only the record of which questions were left out is lost.

**Numbering.** 0076 to 0079 are taken by open PRs, so this takes 0080 and is re-parented
(``down_revision`` only, no schema change) onto whichever migration is the head at merge.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

# Kept to <=32 chars: alembic_version.version_num is varchar(32).
revision: str = "0080_paper_selection"
down_revision: str | Sequence[str] | None = "0076_teacher_upload_idempotency"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("SET lock_timeout = '5s'")
    op.add_column("attempts", sa.Column("selection_snapshot", JSONB, nullable=True))
    op.add_column(
        "question_results",
        sa.Column("not_counted", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute("RESET lock_timeout")


def downgrade() -> None:
    op.execute("SET lock_timeout = '5s'")
    op.drop_column("question_results", "not_counted")
    op.drop_column("attempts", "selection_snapshot")
    op.execute("RESET lock_timeout")
