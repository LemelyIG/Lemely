"""0062_exam_zones: legacy exam dates keep NULL zone; downgrade restores old key."""

from __future__ import annotations

import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory

REVISION = "0062_exam_zones"


def test_revision_chain():
    rev = ScriptDirectory.from_config(Config("alembic.ini")).get_revision(REVISION)
    assert rev is not None
    assert rev.down_revision == "0061_flashcard_generation"
    assert len(REVISION) <= 32


def test_orm_declares_zone_columns_and_key():
    from lemely.db.base import Base
    from lemely.db.models import import_all_models

    import_all_models()
    dates = Base.metadata.tables["exam_dates"]
    assert dates.c.zone.nullable
    unique = next(c for c in dates.constraints if c.name == "uq_exam_dates_variant")
    assert "zone" in {col.name for col in unique.columns}
    assert Base.metadata.tables["student_profiles"].c.exam_zone.nullable


def test_downgrade_then_upgrade_preserves_legacy_unknown_zone(
    migrated_sessionmaker_with_downgrade,
):
    from alembic import command

    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    insert = sa.text(
        "INSERT INTO exam_dates (subject_code, session_month, session_year, paper_number,"
        " paper_variant, zone, exam_date, source) VALUES ('0625', 'may_june', 2026, 2, '22',"
        " :zone, :d, 's')"
    )
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO subjects (code, name) VALUES ('0625', 'Physics')"
                " ON CONFLICT DO NOTHING"
            )
        )
        s.execute(insert, {"zone": "3", "d": "2026-05-12"})
        s.execute(insert, {"zone": "uk", "d": "2026-05-14"})
    downgrade_to("0061_flashcard_generation")
    with sm() as s:
        rows = s.execute(sa.text("SELECT exam_date FROM exam_dates")).all()
        assert len(rows) == 1  # one row per old key
    command.upgrade(Config("alembic.ini"), "head")
    with sm() as s:
        zone = s.execute(sa.text("SELECT zone FROM exam_dates")).scalar_one()
        assert zone is None  # legacy: unknown, never guessed
        s.execute(sa.text("SELECT exam_zone FROM student_profiles"))
