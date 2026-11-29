"""exam zones: zone on exam_dates, exam location and zone on student_profiles

Revision ID: 0062_exam_zones
Revises: 0061_flashcard_generation
Create Date: 2026-11-29 00:00:00.000000

Additive. Cambridge timetables differ by administrative zone (1-6, UK).

* ``exam_dates.zone`` nullable; existing rows keep ``NULL`` (zone unknown, never
  guessed) and are never served to a student. The unique key is replaced by one
  that includes ``zone``.
* ``student_profiles.exam_location`` (where the student sits exams: an ISO
  country code, or ``<ISO>-<city>`` for a country Cambridge splits across
  zones) and ``student_profiles.exam_zone`` (that location's zone, written by
  the app from ``lemely.db.exam_zones``). Both ``NOT NULL`` with server
  defaults ``'EG'`` and ``'3'`` (Egypt, zone 3), so adding them backfills every
  existing row to Egypt and no "unchosen" state exists. ``exam_location`` has no
  CHECK: its ~250 keys are validated by the app, and a constraint would need a
  migration for every list correction. The literals are frozen here rather than
  imported from ``lemely.db.exam_zones``: a migration records the schema as of
  its revision and must not change if those constants later do.

``downgrade`` is lossy by necessity: rows for different zones may share the old
key, so one row per old key is kept (a legacy ``NULL``-zone row if present,
else the lowest zone, UK last) before restoring the old unique key.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0062_exam_zones"
down_revision: str | Sequence[str] | None = "0061_flashcard_generation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ZONES = "'1', '2', '3', '4', '5', '6', 'uk'"
_DEFAULT_LOCATION = "EG"  # Egypt
_DEFAULT_ZONE = "3"  # Egypt's zone


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("exam_dates", sa.Column("zone", sa.String(), nullable=True))
    op.create_check_constraint(
        "ck_exam_dates_zone", "exam_dates", f"zone IS NULL OR zone IN ({_ZONES})"
    )
    op.drop_constraint("uq_exam_dates_variant", "exam_dates", type_="unique")
    op.create_unique_constraint(
        "uq_exam_dates_variant",
        "exam_dates",
        ["subject_code", "session_month", "session_year", "paper_variant", "zone"],
    )
    op.add_column(
        "student_profiles",
        sa.Column("exam_location", sa.String(), nullable=False, server_default=_DEFAULT_LOCATION),
    )
    op.add_column(
        "student_profiles",
        sa.Column("exam_zone", sa.String(), nullable=False, server_default=_DEFAULT_ZONE),
    )
    op.create_check_constraint(
        "ck_student_profiles_exam_zone",
        "student_profiles",
        f"exam_zone IN ({_ZONES})",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint("ck_student_profiles_exam_zone", "student_profiles", type_="check")
    op.drop_column("student_profiles", "exam_zone")
    op.drop_column("student_profiles", "exam_location")
    op.execute(
        """
        DELETE FROM exam_dates a USING exam_dates b
        WHERE a.id <> b.id
          AND a.subject_code = b.subject_code
          AND a.session_month = b.session_month
          AND a.session_year = b.session_year
          AND a.paper_variant = b.paper_variant
          AND (
            (a.zone IS NOT NULL AND b.zone IS NULL)
            OR (a.zone IS NOT NULL AND b.zone IS NOT NULL AND a.zone > b.zone)
            OR (a.zone IS NULL AND b.zone IS NULL AND a.id > b.id)
          )
        """
    )
    op.drop_constraint("uq_exam_dates_variant", "exam_dates", type_="unique")
    op.drop_constraint("ck_exam_dates_zone", "exam_dates", type_="check")
    op.drop_column("exam_dates", "zone")
    op.create_unique_constraint(
        "uq_exam_dates_variant",
        "exam_dates",
        ["subject_code", "session_month", "session_year", "paper_variant"],
    )
