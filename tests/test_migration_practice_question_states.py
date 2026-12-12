"""Migration 0062_practice_question_states: per-question practice-run state (L3).

Additive: one table and one enum type. The downgrade removes exactly those two.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory

from lemely.db.base import Base
from lemely.db.models import import_all_models
from tests.test_migration_tutoring_enums import current_revision, head_revision, upgrade_head

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

import_all_models()

# The quiz-claim revision this migration chains from, and the no-op join that merges it with
# the billing/parent line (``0070_merge_billing_kind_check``); ``0072_merge_practice_automation``
# then joins that with the reference-automation line (``0071_reference_automation``), and
# ``0073_merge_run_claim_practice`` joins that with the upload-run-claim line
# (``0071_upload_run_claim``). ``0074_merge_upload_develop`` then joins that with the upload lane
# (``0071_merge_upload_billing``), ``0075_paper_retry_state`` follows it,
# ``0076_teacher_upload_idempotency`` follows that, ``0080_paper_selection`` follows it, and
# ``0081_pearson_january_session`` follows that. Later migrations sit on top; the tests below
# check the chain by ancestry, so adding one never breaks them.
REVISION = "0062_practice_question_states"
DOWN_REVISION = "0062_quiz_marking_claim"
JOIN_REVISION = "0071_merge_practice_states"
BILLING_HEAD = "0070_merge_billing_kind_check"
AUTOMATION_HEAD = "0071_reference_automation"
AUTOMATION_JOIN_REVISION = "0072_merge_practice_automation"
RUN_CLAIM_HEAD = "0071_upload_run_claim"
HEAD_REVISION = "0073_merge_run_claim_practice"
UPLOAD_JOIN_REVISION = "0074_merge_upload_develop"
PAPER_RETRY_REVISION = "0075_paper_retry_state"
TEACHER_UPLOAD_IDEMPOTENCY_REVISION = "0076_teacher_upload_idempotency"
PAPER_SELECTION_REVISION = "0080_paper_selection"
PEARSON_JANUARY_REVISION = "0081_pearson_january_session"
TABLE = "practice_question_states"
ENUM = "practicecheckstatus"
INDEX = "uq_practice_question_states"


def _tables(session: Session) -> set[str]:
    return set(
        session.execute(
            sa.text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).scalars()
    )


def _types(session: Session) -> set[str]:
    return set(session.execute(sa.text("SELECT typname FROM pg_type")).scalars())


def test_revision_chains_from_the_quiz_claim_and_is_joined_into_the_one_head() -> None:
    script_dir = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = script_dir.get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    join = script_dir.get_revision(JOIN_REVISION)
    assert join is not None
    assert set(join.down_revision or ()) == {REVISION, BILLING_HEAD}
    automation_join = script_dir.get_revision(AUTOMATION_JOIN_REVISION)
    assert automation_join is not None
    assert set(automation_join.down_revision or ()) == {JOIN_REVISION, AUTOMATION_HEAD}
    head = script_dir.get_revision(HEAD_REVISION)
    assert head is not None
    assert set(head.down_revision or ()) == {AUTOMATION_JOIN_REVISION, RUN_CLAIM_HEAD}
    for rev in (REVISION, JOIN_REVISION, AUTOMATION_JOIN_REVISION, HEAD_REVISION):
        assert len(rev) <= 32  # alembic_version.version_num is varchar(32)
    # Ancestry, not an exact head: a migration added later sits on top without breaking this.
    (head,) = script_dir.get_heads()
    assert head_revision() == head
    ancestry = {r.revision for r in script_dir.iterate_revisions(head, "base")}
    assert {
        REVISION,
        TEACHER_UPLOAD_IDEMPOTENCY_REVISION,
        PAPER_SELECTION_REVISION,
        PEARSON_JANUARY_REVISION,
    } <= ancestry
    pearson_january = script_dir.get_revision(PEARSON_JANUARY_REVISION)
    assert pearson_january is not None
    assert pearson_january.down_revision == PAPER_SELECTION_REVISION
    paper_selection = script_dir.get_revision(PAPER_SELECTION_REVISION)
    assert paper_selection is not None
    assert paper_selection.down_revision == TEACHER_UPLOAD_IDEMPOTENCY_REVISION
    teacher_idempotency = script_dir.get_revision(TEACHER_UPLOAD_IDEMPOTENCY_REVISION)
    assert teacher_idempotency is not None
    assert teacher_idempotency.down_revision == PAPER_RETRY_REVISION
    paper_retry = script_dir.get_revision(PAPER_RETRY_REVISION)
    assert paper_retry is not None
    assert paper_retry.down_revision == UPLOAD_JOIN_REVISION
    upload_join = script_dir.get_revision(UPLOAD_JOIN_REVISION)
    assert upload_join is not None
    assert HEAD_REVISION in (upload_join.down_revision or ())


def test_the_table_matches_the_orm_and_is_unique_per_question(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as session:
        assert TABLE in _tables(session)
        indexes = dict(
            session.execute(
                sa.text("SELECT indexname, indexdef FROM pg_indexes WHERE tablename = :t"),
                {"t": TABLE},
            )
            .tuples()
            .all()
        )
        assert INDEX in indexes
        assert "UNIQUE" in indexes[INDEX]
        assert "(submission_id, quiz_question_id)" in indexes[INDEX]
        diff = compare_metadata(
            MigrationContext.configure(session.connection(), opts={"compare_type": True}),
            Base.metadata,
        )
    assert [d for d in diff if TABLE in repr(d)] == []


def test_upgrade_downgrade_upgrade_round_trip(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade

    downgrade_to(DOWN_REVISION)

    with sm() as session:
        assert current_revision(session) == DOWN_REVISION
        assert TABLE not in _tables(session)
        assert ENUM not in _types(session)

    upgrade_head()

    with sm() as session:
        assert current_revision(session) == head_revision()
        assert TABLE in _tables(session)
        assert ENUM in _types(session)


def test_check_attempts_is_a_not_null_integer_defaulting_to_zero(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker.begin() as session:
        row = session.execute(
            sa.text(
                "SELECT data_type, is_nullable, column_default FROM information_schema.columns "
                "WHERE table_name = :t AND column_name = 'check_attempts'"
            ),
            {"t": TABLE},
        ).one()
    assert row.data_type == "integer"
    assert row.is_nullable == "NO"
    assert row.column_default == "0"
