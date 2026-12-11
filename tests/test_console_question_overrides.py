from __future__ import annotations

from alembic.config import Config
from alembic.script import ScriptDirectory

from lemely.db.base import Base
from lemely.db.models import import_all_models
from tests.test_migration_tutoring_enums import object_names, public_tables


def _orm_names() -> set[str]:
    import_all_models()
    table = Base.metadata.tables["console_question_overrides"]
    return {str(item.name) for item in table.constraints} | {
        str(item.name) for item in table.indexes
    }


def test_console_question_override_schema_and_migration_head() -> None:
    import_all_models()
    table = Base.metadata.tables["console_question_overrides"]

    assert set(table.columns.keys()) == {
        "id",
        "teacher_paper_id",
        "question_id",
        "awarded_marks",
        "breakdown",
        "note",
        "actor_id",
        "overridden_at",
    }
    assert table.columns["teacher_paper_id"].foreign_keys.pop().ondelete == "CASCADE"
    assert table.columns["actor_id"].nullable is False
    assert table.columns["breakdown"].nullable is True
    assert table.columns["note"].nullable is True
    assert {
        tuple(constraint.columns.keys())
        for constraint in table.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    } == {("teacher_paper_id", "question_id")}

    script = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script.get_revision("0082_console_question_overrides")
    assert revision is not None
    assert revision.down_revision == "0081_pearson_january_session"
    # Ancestry, not an exact head: the missing-pages chain (0077-0079) sits on top of 0082.
    (head,) = script.get_heads()
    assert revision.revision in {r.revision for r in script.iterate_revisions(head, "base")}


def test_console_question_override_migration_downgrades_additively(
    migrated_sessionmaker_with_downgrade,
) -> None:
    from lemely.db.models import import_all_models
    from tests.test_migration_tutoring_enums import current_revision, head_revision

    sessionmaker, downgrade_to = migrated_sessionmaker_with_downgrade
    import_all_models()
    with sessionmaker() as session:
        assert object_names(session, ["console_question_overrides"]) == _orm_names()
        assert current_revision(session) == head_revision()

    downgrade_to("0081_pearson_january_session")
    with sessionmaker() as session:
        assert current_revision(session) == "0081_pearson_january_session"
        assert "console_question_overrides" not in public_tables(session)
        assert "teacher_papers" in public_tables(session)
