"""Migration 0069_scheme_erased_guard: no generation may point at an erased scheme copy.

The foreign key from ``marking_generations`` to ``upload_scheme_versions`` takes only ``KEY SHARE``
on the copy, which the erase's ``NO KEY UPDATE`` does not conflict with, so a generation could be
written against a copy the job emptied a moment before (review I2). The migration adds a trigger
whose lookup takes ``FOR SHARE`` on the copy. These tests run it on a real migrated database, with
two sessions for the race, because the trigger and the lock are what is under test.
"""

from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.exc import IntegrityError, OperationalError

from lemely.db.models.enums import Role
from lemely.db.scheme_retention import (
    ERASED_SCHEME_CONSTRAINT,
    SchemeErasedError,
    erase_unused_schemes,
    find_reusable_scheme,
    translate_erased_scheme,
)
from tests.marking_fixtures import seed_upload, seed_user
from tests.test_migration_scheme_unused_since import _version
from tests.test_migration_tutoring_enums import current_revision, head_revision, upgrade_head

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

REVISION = "0069_scheme_erased_guard"
DOWN_REVISION = "0068_scheme_unused_since"
TRIGGER = "trg_marking_generations_refuse_erased_scheme"
FUNCTION = "marking_generations_refuse_erased_scheme"
TABLE = "marking_generations"
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)

_INSERT_GENERATION = sa.text(
    "INSERT INTO marking_generations (upload_id, run_attempt, generation, lane, scope, state, "
    "claim_identity, consent_at, main_epoch, mcq_epoch, lease_expires_at, scheme_version_id) "
    "VALUES (:u, 0, 1, 'main', 'partial', 'claimed', 'photos', :now, 0, 0, :exp, :v) "
    "RETURNING id"
)


def _insert_generation(session: Session, upload: uuid.UUID, version: uuid.UUID | None) -> uuid.UUID:
    now = datetime.now(UTC)
    return session.execute(
        _INSERT_GENERATION,
        {"u": upload, "now": now, "exp": now + timedelta(minutes=15), "v": version},
    ).scalar_one()


def _erase(sm: sessionmaker[Session], version: uuid.UUID) -> None:
    """What the erase job writes: the scheme gone and the copy retired."""
    with sm.begin() as session:
        session.execute(
            sa.text(
                "UPDATE upload_scheme_versions SET scheme = NULL, "
                "retired_at = COALESCE(retired_at, now()) WHERE id = :v"
            ),
            {"v": version},
        )


def _pointer(sm: sessionmaker[Session], generation: uuid.UUID) -> uuid.UUID | None:
    with sm() as session:
        return session.execute(
            sa.text("SELECT scheme_version_id FROM marking_generations WHERE id = :g"),
            {"g": generation},
        ).scalar_one()


def _generations_at_erased_copies(sm: sessionmaker[Session]) -> int:
    with sm() as session:
        return int(
            session.execute(
                sa.text(
                    "SELECT count(*) FROM marking_generations g "
                    "JOIN upload_scheme_versions v ON v.id = g.scheme_version_id "
                    "WHERE v.scheme IS NULL"
                )
            ).scalar_one()
        )


def _constraint(exc: BaseException) -> str | None:
    diag = getattr(getattr(exc, "orig", None), "diag", None)
    return getattr(diag, "constraint_name", None)


def _sqlstate(exc: BaseException) -> str | None:
    return getattr(getattr(exc, "orig", None), "sqlstate", None)


def _owner_and_upload(sm: sessionmaker[Session]) -> uuid.UUID:
    return seed_upload(sm, seed_user(sm, Role.student))


# --- the chain ---------------------------------------------------------------------


def test_revision_chain_and_length() -> None:
    revision = ScriptDirectory.from_config(Config("alembic.ini")).get_revision(REVISION)
    assert revision is not None
    assert revision.down_revision == DOWN_REVISION
    assert len(REVISION) <= 32  # alembic_version.version_num is varchar(32)


def test_chain_is_linear() -> None:
    """One head, and REVISION is on the chain below it (not pinned to being the head)."""
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    (head,) = script.get_heads()
    ancestry = {r.revision for r in script.iterate_revisions(head, "base")}
    assert REVISION in ancestry
    assert DOWN_REVISION in ancestry


# --- shape -------------------------------------------------------------------------


def test_the_trigger_is_an_after_row_trigger_on_the_pointer(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    with migrated_sessionmaker() as session:
        definition = session.execute(
            sa.text(
                "SELECT pg_get_triggerdef(t.oid) FROM pg_trigger t "
                "WHERE t.tgname = :n AND NOT t.tgisinternal"
            ),
            {"n": TRIGGER},
        ).scalar_one_or_none()
    assert definition is not None
    assert "AFTER INSERT OR UPDATE OF scheme_version_id ON public.marking_generations" in definition
    assert "FOR EACH ROW" in definition
    assert f"EXECUTE FUNCTION {FUNCTION}()" in definition


def test_the_function_returns_a_trigger(migrated_sessionmaker: sessionmaker[Session]) -> None:
    with migrated_sessionmaker() as session:
        returns = session.execute(
            sa.text(
                "SELECT format_type(p.prorettype, NULL) FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.proname = :f"
            ),
            {"f": FUNCTION},
        ).scalar_one_or_none()
    assert returns == "trigger"


# --- what the guard refuses and allows ------------------------------------------------


def test_insert_against_an_erased_copy_fails(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    erased = _version(sm, upload, 1, scheme=False)
    with pytest.raises(IntegrityError) as caught, sm.begin() as session:
        _insert_generation(session, upload, erased)
    assert _sqlstate(caught.value) == "23514"
    assert _constraint(caught.value) == ERASED_SCHEME_CONSTRAINT
    assert _generations_at_erased_copies(sm) == 0


def test_update_to_an_erased_copy_fails(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    live = _version(sm, upload, 1)
    erased = _version(sm, upload, 2, scheme=False)
    with sm.begin() as session:
        generation = _insert_generation(session, upload, live)
    with pytest.raises(IntegrityError) as caught, sm.begin() as session:
        session.execute(
            sa.text("UPDATE marking_generations SET scheme_version_id = :v WHERE id = :g"),
            {"v": erased, "g": generation},
        )
    assert _sqlstate(caught.value) == "23514"
    assert _constraint(caught.value) == ERASED_SCHEME_CONSTRAINT
    assert _pointer(sm, generation) == live


def test_insert_against_a_live_copy_works(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    live = _version(sm, upload, 1)
    with sm.begin() as session:
        generation = _insert_generation(session, upload, live)
    assert _pointer(sm, generation) == live


def test_update_to_a_live_copy_works(migrated_sessionmaker: sessionmaker[Session]) -> None:
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    first = _version(sm, upload, 1)
    with sm.begin() as session:
        session.execute(
            sa.text("UPDATE upload_scheme_versions SET retired_at = now() WHERE id = :v"),
            {"v": first},
        )
    second = _version(sm, upload, 2)
    with sm.begin() as session:
        generation = _insert_generation(session, upload, first)
    with sm.begin() as session:
        session.execute(
            sa.text("UPDATE marking_generations SET scheme_version_id = :v WHERE id = :g"),
            {"v": second, "g": generation},
        )
    assert _pointer(sm, generation) == second


def test_a_copy_retired_but_still_holding_its_scheme_is_not_erased(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """Only a missing scheme is refused; retiring alone does not erase anything."""
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    held = _version(sm, upload, 1)
    with sm.begin() as session:
        session.execute(
            sa.text("UPDATE upload_scheme_versions SET retired_at = now() WHERE id = :v"),
            {"v": held},
        )
        generation = _insert_generation(session, upload, held)
    assert _pointer(sm, generation) == held


def test_a_generation_with_no_copy_is_not_checked(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    with sm.begin() as session:
        generation = _insert_generation(session, upload, None)
    live = _version(sm, upload, 1)
    with sm.begin() as session:
        session.execute(
            sa.text("UPDATE marking_generations SET scheme_version_id = :v WHERE id = :g"),
            {"v": live, "g": generation},
        )
        session.execute(
            sa.text("UPDATE marking_generations SET scheme_version_id = NULL WHERE id = :g"),
            {"g": generation},
        )
    assert _pointer(sm, generation) is None


def test_a_generation_that_already_points_at_a_copy_the_job_erased_stays_writable(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """Ended work keeps pointing at its erased copy, and its rows must still be updatable."""
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    copy = _version(sm, upload, 1)
    with sm.begin() as session:
        generation = _insert_generation(session, upload, copy)
    _erase(sm, copy)
    with sm.begin() as session:
        # A write that names the pointer without moving it, and one that leaves it out.
        session.execute(
            sa.text(
                "UPDATE marking_generations SET scheme_version_id = scheme_version_id WHERE id = :g"
            ),
            {"g": generation},
        )
        session.execute(
            sa.text("UPDATE marking_generations SET lease_expires_at = now() WHERE id = :g"),
            {"g": generation},
        )
    assert _pointer(sm, generation) == copy


def test_a_missing_copy_is_left_to_the_foreign_key(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    with pytest.raises(IntegrityError) as caught, sm.begin() as session:
        _insert_generation(session, upload, uuid.uuid4())
    assert _sqlstate(caught.value) == "23503"  # foreign_key_violation, not the guard
    assert _constraint(caught.value) != ERASED_SCHEME_CONSTRAINT


# --- the handled failure -------------------------------------------------------------


def test_the_guard_error_is_translated_to_a_domain_error(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    erased = _version(sm, upload, 1, scheme=False)
    with (
        pytest.raises(SchemeErasedError) as caught,
        sm.begin() as session,
        translate_erased_scheme(),
    ):
        _insert_generation(session, upload, erased)
    assert isinstance(caught.value.__cause__, IntegrityError)


def test_any_other_integrity_error_passes_through_untranslated(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    with pytest.raises(IntegrityError), sm.begin() as session, translate_erased_scheme():
        _insert_generation(session, upload, uuid.uuid4())


def test_a_reuse_and_its_insert_in_one_transaction_do_not_block_each_other(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """The reuse holds ``NO KEY UPDATE`` on the copy; the guard's ``FOR SHARE`` is one owner."""
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    copy = _version(sm, upload, 1)
    with sm.begin() as session:
        session.execute(sa.text("SET LOCAL lock_timeout = '5s'"))  # fail, never hang
        reused = find_reusable_scheme(
            session, upload, "rev-1", source_kind="corpus", input_identity="i"
        )
        assert reused is not None
        generation = _insert_generation(session, upload, reused.id)
    assert _pointer(sm, generation) == copy


# --- the race --------------------------------------------------------------------------


class _Insert(threading.Thread):
    """Insert one generation in its own connection and record how it ended."""

    def __init__(self, sm: sessionmaker[Session], upload: uuid.UUID, version: uuid.UUID) -> None:
        super().__init__(daemon=True)
        self._sm = sm
        self._upload = upload
        self._version = version
        self.pid = threading.Event()
        self.backend: int | None = None
        self.error: BaseException | None = None
        self.generation: uuid.UUID | None = None

    def run(self) -> None:
        with self._sm() as session:
            self.backend = session.execute(sa.text("SELECT pg_backend_pid()")).scalar_one()
            self.pid.set()
            try:
                self.generation = _insert_generation(session, self._upload, self._version)
                session.commit()
            except Exception as exc:
                session.rollback()
                self.error = exc


def _waits_for_a_lock(sm: sessionmaker[Session], insert: _Insert, seconds: float = 10.0) -> bool:
    """True once ``insert``'s backend waits on a lock; False if it ends first or time runs out."""
    assert insert.pid.wait(seconds)
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and insert.is_alive():
        with sm() as session:
            waiting = session.execute(
                sa.text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE pid = :p AND wait_event_type = 'Lock'"
                ),
                {"p": insert.backend},
            ).scalar_one()
        if waiting:
            return True
        time.sleep(0.05)
    return False


def _unused_for_sixty_days(sm: sessionmaker[Session], version: uuid.UUID) -> None:
    with sm.begin() as session:
        session.execute(
            sa.text("UPDATE upload_scheme_versions SET unused_since = :t WHERE id = :v"),
            {"t": NOW - timedelta(days=60), "v": version},
        )


def test_an_insert_waits_for_an_erase_in_flight_then_fails(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """The erase holds the copy, the insert waits for it, and ends refused, never pointing at it."""
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    copy = _version(sm, upload, 1)
    eraser = sm()
    insert = _Insert(sm, upload, copy)
    try:
        eraser.execute(
            sa.text(
                "UPDATE upload_scheme_versions SET scheme = NULL, retired_at = now() WHERE id = :v"
            ),
            {"v": copy},
        )
        insert.start()
        blocked = _waits_for_a_lock(sm, insert)
    finally:
        eraser.commit()
        eraser.close()
        insert.join(30)
    assert blocked, "the insert did not wait for the erase: the foreign key's KEY SHARE does not"
    assert not insert.is_alive()
    assert isinstance(insert.error, IntegrityError)
    assert _constraint(insert.error) == ERASED_SCHEME_CONSTRAINT
    assert _generations_at_erased_copies(sm) == 0


def test_an_insert_that_waited_for_an_erase_that_rolled_back_succeeds(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    copy = _version(sm, upload, 1)
    eraser = sm()
    insert = _Insert(sm, upload, copy)
    try:
        eraser.execute(
            sa.text(
                "UPDATE upload_scheme_versions SET scheme = NULL, retired_at = now() WHERE id = :v"
            ),
            {"v": copy},
        )
        insert.start()
        blocked = _waits_for_a_lock(sm, insert)
    finally:
        eraser.rollback()
        eraser.close()
        insert.join(30)
    assert blocked
    assert insert.error is None
    assert insert.generation is not None
    assert _pointer(sm, insert.generation) == copy


def test_an_erase_skips_a_copy_an_insert_in_flight_holds(
    migrated_sessionmaker: sessionmaker[Session],
) -> None:
    """The insert holds the copy, the erase neither waits nor erases it, the generation lands."""
    sm = migrated_sessionmaker
    upload = _owner_and_upload(sm)
    copy = _version(sm, upload, 1)
    _unused_for_sixty_days(sm, copy)
    inserter = sm()
    try:
        generation = _insert_generation(inserter, upload, copy)  # not committed yet
        with sm.begin() as session:
            session.execute(sa.text("SET LOCAL lock_timeout = '5s'"))  # fail, never hang
            erased = erase_unused_schemes(session, now=NOW)
    finally:
        inserter.commit()
        inserter.close()
    assert erased == 0
    assert _pointer(sm, generation) == copy
    assert _generations_at_erased_copies(sm) == 0
    # A later pass sees the committed reference and must still leave the copy intact.
    with sm.begin() as session:
        assert erase_unused_schemes(session, now=NOW) == 0
    with sm() as session:
        assert (
            session.execute(
                sa.text("SELECT scheme IS NOT NULL FROM upload_scheme_versions WHERE id = :v"),
                {"v": copy},
            ).scalar_one()
            is True
        )


# --- the migration itself ---------------------------------------------------------------------


def _catalog(session: Session) -> tuple[set[Any], set[Any]]:
    triggers = {
        tuple(r)
        for r in session.execute(
            sa.text("SELECT tgname, tgrelid::regclass::text FROM pg_trigger WHERE NOT tgisinternal")
        )
    }
    functions = {
        r[0]
        for r in session.execute(
            sa.text(
                "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public'"
            )
        )
    }
    return triggers, functions


def test_downgrade_drops_exactly_the_trigger_and_function_then_upgrade_restores_them(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    with sm() as session:
        assert current_revision(session) == head_revision()
        at_head = _catalog(session)

    downgrade_to(DOWN_REVISION)
    upload = _owner_and_upload(sm)
    erased = _version(sm, upload, 1, scheme=False)
    with sm() as session:
        assert current_revision(session) == DOWN_REVISION
        before_triggers, before_functions = _catalog(session)
    assert at_head[0] - before_triggers == {(TRIGGER, TABLE)}
    assert before_triggers - at_head[0] == set()
    assert at_head[1] - before_functions == {FUNCTION}
    assert before_functions - at_head[1] == set()
    with sm.begin() as session:  # the guard is gone: an erased copy is accepted again
        survivor = _insert_generation(session, upload, erased)
    assert _pointer(sm, survivor) == erased

    upgrade_head()
    with sm() as session:
        assert current_revision(session) == head_revision()
        assert _catalog(session) == at_head
    # No backfill and no validation: the row written while the guard was down stays as it was.
    assert _pointer(sm, survivor) == erased
    other = _owner_and_upload(sm)
    other_erased = _version(sm, other, 1, scheme=False)
    with pytest.raises(IntegrityError), sm.begin() as session:
        _insert_generation(session, other, other_erased)


def _upgrade_or_downgrade_while_locked(
    sm: sessionmaker[Session], action: Callable[[], None], lock_mode: str
) -> tuple[float, BaseException | None]:
    """Run ``action`` while another session holds ``lock_mode`` on the table; time how it ends."""
    outcome: list[BaseException | None] = []

    def run() -> None:
        try:
            action()
            outcome.append(None)
        except BaseException as exc:
            outcome.append(exc)

    holder = sm()
    started = time.monotonic()
    try:
        holder.execute(sa.text(f"LOCK TABLE {TABLE} IN {lock_mode} MODE"))
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        worker.join(40)
    finally:
        holder.rollback()
        holder.close()
    worker.join(10)
    assert outcome, "the migration was still waiting for the lock after 40 seconds"
    return time.monotonic() - started, outcome[0]


def test_a_held_lock_fails_the_upgrade_in_seconds_and_changes_nothing(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    downgrade_to(DOWN_REVISION)
    elapsed, error = _upgrade_or_downgrade_while_locked(sm, upgrade_head, "ROW EXCLUSIVE")
    assert isinstance(error, OperationalError)
    assert "lock timeout" in str(error)
    assert 3 <= elapsed < 30
    with sm() as session:
        assert current_revision(session) == DOWN_REVISION
        assert (TRIGGER, TABLE) not in _catalog(session)[0]
    upgrade_head()  # once the lock is gone, re-running is safe
    with sm() as session:
        assert (TRIGGER, TABLE) in _catalog(session)[0]


def test_a_held_lock_fails_the_downgrade_in_seconds_and_changes_nothing(
    migrated_sessionmaker_with_downgrade: tuple[sessionmaker[Session], Callable[[str], None]],
) -> None:
    sm, downgrade_to = migrated_sessionmaker_with_downgrade
    elapsed, error = _upgrade_or_downgrade_while_locked(
        sm, lambda: downgrade_to(DOWN_REVISION), "ACCESS SHARE"
    )
    assert isinstance(error, OperationalError)
    assert "lock timeout" in str(error)
    assert 3 <= elapsed < 30
    with sm() as session:
        assert current_revision(session) == head_revision()
        assert (TRIGGER, TABLE) in _catalog(session)[0]
