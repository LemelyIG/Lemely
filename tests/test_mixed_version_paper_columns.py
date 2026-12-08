"""Old and new app revisions share ``teacher_papers`` during a rolling deploy (migration 0075).

The migration runs before the new image rolls out, so for a while the previous revision keeps
inserting and updating rows through a model that does not map ``retired_attempt_id``,
``retired_report_digest`` or ``cover_read_started_at``. Pins, on a real database:

* the previous revision's statements (built from the table minus the three columns, so they never
  name them) still run: an insert needs no value for them, and no update of theirs touches them;
* the new code handles the NULLs those rows carry exactly as the old code read them, and its own
  writes to such rows work;
* a write by the old revision that concludes a read the new code re-opened leaves a marker behind
  that the new code ignores (it is meaningful only while the cover is unread).

The same old-style insert and updates run against a migrated database in
``test_migration_0075_paper_retry_state``. A column that is NOT NULL without a default breaks the
first test with a not-null violation (checked by flipping ``cover_read_started_at`` in the model).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import sqlalchemy as sa

from lemely.core.cover_match import MatchOutcome
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.teacher_paper_repo import _stored_report
from lemely.web.services.upload_batches import effective_link
from tests.bulk_upload_fixtures import pg_sessionmaker, seed_batch  # noqa: F401
from tests.cover_link_fixtures import World, repo_for, seed_world
from tests.test_attempt_repo import _report
from tests.test_teacher_paper_link import _attempt

if TYPE_CHECKING:
    from sqlalchemy.orm import Session, sessionmaker

NEW_COLUMNS = ("retired_attempt_id", "retired_report_digest", "cover_read_started_at")
NO_NAME = MatchOutcome("no_name", None, (), 0.0, 0.0)
REPORT = _stored_report(_report())


class PreviousRevision:
    """The previous revision's statements: ``teacher_papers`` without the three new columns."""

    def __init__(self, sm: sessionmaker[Session]) -> None:
        self.sm = sm
        engine = sm.kw["bind"]
        kept = [
            c["name"]
            for c in sa.inspect(engine).get_columns("teacher_papers")
            if c["name"] not in NEW_COLUMNS
        ]
        assert len(kept) == len(sa.inspect(engine).get_columns("teacher_papers")) - 3
        self.t = sa.Table(
            "teacher_papers", sa.MetaData(), autoload_with=engine, include_columns=kept
        )

    def insert(self, owner: uuid.UUID, batch: uuid.UUID, **fields: Any) -> uuid.UUID:
        values: dict[str, Any] = {
            "uploaded_by": owner,
            "storage_path": f"teacher/{owner}/{uuid.uuid4().hex}/scan.pdf",
            "batch_id": batch,
        }
        values.update(fields)
        with self.sm.begin() as session:
            return session.execute(
                sa.insert(self.t).values(**values).returning(self.t.c.id)
            ).scalar_one()

    def _update(self, paper: uuid.UUID, *where: Any, **values: Any) -> int:
        with self.sm.begin() as session:
            result = session.execute(
                sa.update(self.t).where(self.t.c.id == paper, *where).values(**values)
            )
            return int(result.rowcount)  # type: ignore[attr-defined]

    def write_report(self, paper: uuid.UUID, report: dict[str, Any]) -> None:
        self._update(paper, status="complete", report_json=report, error=None)

    def reset_cover_read(self, paper: uuid.UUID) -> int:
        return self._update(
            paper,
            self.t.c.link_state == "read_failed",
            link_state=None,
            updated_at=self.t.c.updated_at,
        )

    def mark_read_failed(self, paper: uuid.UUID) -> int:
        return self._update(
            paper,
            self.t.c.link_state.is_(None),
            link_state="read_failed",
            updated_at=self.t.c.updated_at,
        )

    def write_match(self, paper: uuid.UUID, state: str) -> int:
        return self._update(
            paper, link_state=state, link_candidates=[], updated_at=self.t.c.updated_at
        )

    def set_pointer(self, paper: uuid.UUID, attempt: uuid.UUID | None) -> int:
        return self._update(paper, result_attempt_id=attempt, updated_at=self.t.c.updated_at)

    def soft_delete(self, paper: uuid.UUID, at: datetime | None) -> int:
        return self._update(paper, deleted_at=at)


def _new_columns(sm: sessionmaker[Session], paper: uuid.UUID) -> tuple[Any, Any, Any]:
    with sm() as session:
        row = session.execute(
            sa.select(
                TeacherPaper.retired_attempt_id,
                TeacherPaper.retired_report_digest,
                TeacherPaper.cover_read_started_at,
            ).where(TeacherPaper.id == paper)
        ).one()
    return tuple(row)  # type: ignore[return-value]


def _state(sm: sessionmaker[Session], paper: uuid.UUID) -> str:
    row = repo_for(sm).get(paper)
    assert row is not None
    link = effective_link(row, {})
    assert link is not None
    return link.state


def _old_paper(
    sm: sessionmaker[Session], w: World, old: PreviousRevision, link_state: str | None
) -> uuid.UUID:
    """A marked paper the previous revision wrote end to end."""
    paper = old.insert(w.t1, seed_batch(sm, w.t1), link_state=link_state)
    old.write_report(paper, REPORT)
    return paper


# -- the previous revision's statements still run ------------------------------------------------


def test_the_previous_revisions_insert_and_updates_run_and_leave_the_new_columns_null(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    old = PreviousRevision(sm)

    paper = old.insert(w.t1, seed_batch(sm, w.t1))  # the insert never names the columns
    assert _new_columns(sm, paper) == (None, None, None)

    old.write_report(paper, REPORT)
    assert old.mark_read_failed(paper) == 1
    assert old.reset_cover_read(paper) == 1
    assert old.write_match(paper, "weak") == 1
    assert old.set_pointer(paper, _attempt(sm, w.amira)) == 1
    assert old.set_pointer(paper, None) == 1
    now = datetime.now(UTC)
    assert old.soft_delete(paper, now) == 1
    assert old.soft_delete(paper, None) == 1

    assert _new_columns(sm, paper) == (None, None, None)


def test_the_previous_revision_reads_a_row_the_new_code_filled_and_leaves_it_as_it_was(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    old = PreviousRevision(sm)
    paper = _old_paper(sm, w, old, "read_failed")
    kept, digest, started = uuid.uuid4(), "d" * 64, datetime.now(UTC)
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == paper)
            .values(
                retired_attempt_id=kept, retired_report_digest=digest, cover_read_started_at=started
            )
        )

    with sm() as session:
        seen = session.execute(sa.select(old.t).where(old.t.c.id == paper)).one()
    assert (
        seen.link_state == "read_failed"
    )  # the old model reads its own columns, whatever else is there
    assert old.write_match(paper, "no_name") == 1
    assert old.set_pointer(paper, None) == 1

    assert _new_columns(sm, paper) == (kept, digest, started)


# -- the new code over rows the previous revision wrote ------------------------------------------


def test_the_new_code_reads_and_writes_rows_the_previous_revision_wrote(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    old = PreviousRevision(sm)
    repo = repo_for(sm)
    failed = _old_paper(sm, w, old, "read_failed")
    unread = _old_paper(sm, w, old, None)

    row = repo.get(failed)
    assert row is not None
    assert (row.cover_read_started_at, row.cover_retry_stale) == (None, False)
    assert _state(sm, failed) == "read_failed"
    assert _state(sm, unread) == "no_name"  # graded and unread: as the old code showed it

    retry = datetime.now(UTC)
    assert repo.reset_cover_read(failed, actor_id=w.t1, retry_token=retry) is True
    assert _state(sm, failed) == "reading"
    assert repo.record_match(failed, NO_NAME, retry_token=retry) == "no_name"
    assert _new_columns(sm, failed) == (None, None, None)

    assert repo.record_match(unread, NO_NAME) == "no_name"  # no token: the run's own read
    repo.set_student(failed, actor_id=w.t1, student_id=w.amira)
    assert _new_columns(sm, failed) == (None, None, None)


def test_a_paper_the_previous_revision_reopened_cannot_be_reset_by_the_new_code(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    old = PreviousRevision(sm)
    repo = repo_for(sm)
    paper = _old_paper(sm, w, old, "read_failed")
    assert old.reset_cover_read(paper) == 1  # the old retry: link cleared, no marker

    assert repo.reset_cover_read(paper, actor_id=w.t1, retry_token=datetime.now(UTC)) is False
    assert _state(sm, paper) == "no_name"
    assert _new_columns(sm, paper) == (None, None, None)


def test_a_marker_an_old_write_leaves_behind_is_ignored_once_the_cover_is_read(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    w = seed_world(sm)
    old = PreviousRevision(sm)
    repo = repo_for(sm)
    paper = _old_paper(sm, w, old, "read_failed")
    retry = datetime.now(UTC)
    assert repo.reset_cover_read(paper, actor_id=w.t1, retry_token=retry) is True

    assert old.write_match(paper, "weak") == 1  # an old instance concludes it; it knows no marker

    assert _new_columns(sm, paper)[2] == retry  # left behind
    assert _state(sm, paper) == "weak"
    assert repo.reset_cover_read(paper, actor_id=w.t1, retry_token=datetime.now(UTC)) is False
    assert (
        repo.record_match(paper, NO_NAME, retry_token=retry) is None
    )  # the new worker's read is moot
    assert _state(sm, paper) == "weak"
