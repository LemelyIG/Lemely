"""0081_pearson_january_session: ``sessionmonth`` gains ``january``; the downgrade is safe.

``papers.paper_variant`` carries the Pearson tier and R flag by convention
(``lemely.db.pearson_paper``), so the enum value is the only schema change.
"""

from __future__ import annotations

import uuid

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from lemely.db.models.enums import SessionMonth

REVISION = "0081_pearson_january_session"

_PAPER = sa.text(
    "INSERT INTO papers (board, subject_code, session_month, session_year, paper_number,"
    " paper_variant) VALUES ('edexcel', '4MA1', :month, :year, 1, 2)"
)


def _parent() -> str:
    rev = ScriptDirectory.from_config(Config("alembic.ini")).get_revision(REVISION)
    assert rev is not None
    assert isinstance(rev.down_revision, str)  # one parent: this migration is not a merge
    return rev.down_revision


def _head() -> str:
    """The script head. Later revisions stack on this one, so a refused or round-tripped
    downgrade ends at the head, which is this revision only while nothing follows it."""
    head = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
    assert head is not None
    return head


def _enum_labels(session: Session) -> list[str]:
    rows = session.execute(sa.text("SELECT unnest(enum_range(NULL::sessionmonth))::text")).all()
    return [row[0] for row in rows]


def _seed_subject(session: Session) -> None:
    session.execute(
        sa.text(
            "INSERT INTO subjects (code, name, board)"
            " VALUES ('4MA1', 'Mathematics A', 'edexcel') ON CONFLICT DO NOTHING"
        )
    )


def test_revision_id_fits_the_alembic_version_column() -> None:
    assert len(REVISION) <= 32
    _parent()


def test_upgrade_adds_exactly_january_after_the_four_cambridge_months(
    migrated_sessionmaker_with_downgrade,
) -> None:
    sm, _ = migrated_sessionmaker_with_downgrade
    with sm() as s:
        labels = _enum_labels(s)
    assert labels == ["may_june", "oct_nov", "feb_mar", "specimen", "january"]
    # The ORM enum and the database type agree member for member.
    assert set(labels) == {member.value for member in SessionMonth}


def test_a_january_paper_is_a_different_row_from_june_of_the_same_year(
    migrated_sessionmaker_with_downgrade,
) -> None:
    sm, _ = migrated_sessionmaker_with_downgrade
    with sm.begin() as s:
        _seed_subject(s)
        s.execute(_PAPER, {"month": "january", "year": 2019})
        s.execute(_PAPER, {"month": "may_june", "year": 2019})
        with pytest.raises(IntegrityError), s.begin_nested():
            s.execute(_PAPER, {"month": "january", "year": 2019})
    with sm() as s:
        count = s.execute(sa.text("SELECT count(*) FROM papers WHERE subject_code = '4MA1'"))
        assert count.scalar_one() == 2


def test_downgrade_refuses_while_a_january_row_exists(
    migrated_sessionmaker_with_downgrade,
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    with sm.begin() as s:
        _seed_subject(s)
        s.execute(_PAPER, {"month": "january", "year": 2021})
    with pytest.raises(RuntimeError, match=r"papers\.session_month"):
        downgrade_to(_parent())
    # Nothing moved: still at the head (the whole downgrade rolled back), row intact, value
    # still in the type.
    with sm() as s:
        assert s.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one() == (
            _head()
        )
        assert s.execute(sa.text("SELECT count(*) FROM papers")).scalar_one() == 1
        assert "january" in _enum_labels(s)


def test_upgrade_downgrade_upgrade_round_trips(migrated_sessionmaker_with_downgrade) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    downgrade_to(_parent())
    with sm() as s:
        assert s.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one() == (
            _parent()
        )
        # PostgreSQL cannot drop an enum value: it stays, and the re-upgrade is a no-op on it.
        assert _enum_labels(s).count("january") == 1
    command.upgrade(Config("alembic.ini"), "head")
    with sm.begin() as s:
        assert s.execute(sa.text("SELECT version_num FROM alembic_version")).scalar_one() == (
            _head()
        )
        assert _enum_labels(s).count("january") == 1
        _seed_subject(s)
        s.execute(_PAPER, {"month": "january", "year": 2020})
        row = s.execute(sa.text("SELECT session_month::text FROM papers")).scalar_one()
        assert row == "january"


def test_downgrade_with_no_january_row_succeeds_even_with_other_papers(
    migrated_sessionmaker_with_downgrade,
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    with sm.begin() as s:
        s.execute(
            sa.text(
                "INSERT INTO subjects (code, name) VALUES ('0580', 'Mathematics')"
                " ON CONFLICT DO NOTHING"
            )
        )
        s.execute(
            sa.text(
                "INSERT INTO papers (id, subject_code, session_month, session_year,"
                " paper_number, paper_variant)"
                " VALUES (:id, '0580', 'may_june', 2023, 1, 2)"
            ),
            {"id": uuid.uuid4()},
        )
    downgrade_to(_parent())
    with sm() as s:
        assert s.execute(sa.text("SELECT count(*) FROM papers")).scalar_one() == 1
