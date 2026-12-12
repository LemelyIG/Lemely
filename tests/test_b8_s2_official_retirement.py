"""B8 slice 2: an official result retires the feature's rows (design v17 §4.2, R1 and m8).

When an ordinary teacher finish or student ``persist_correction`` commits a real result, the same
transaction must leave no partial or unknown result standing beside it: the current main partial
becomes ``replaced``, waiting main claims and drafts become ``superseded`` with their content
cleared, and a live partial publication is retired with ``official_result``. Side rows, rows that
already ended, and anything official are left alone.

**R1, storage.** Each test reads the rows back directly, so deleting a write goes red whatever a
reader would have shown. **m8, off path.** The statements run whether the feature is on or off, so
they read no switch, add no statement beyond those on the two feature tables, and on a record
with no feature rows leave the official rows exactly as an unpatched run does. A failing
retirement fails the whole finish. The lock order is v17 §4.1: record, then generations, then the
review and attempt rows, then publications.

``TeacherPaperRepository.finish`` on this branch is the single-path predecessor of the upload
lane's ``_finish_once(sync=True/False)``; the retirement belongs inside that one transaction, so
one test class covers it here and the call site moves with it at integration.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError

from lemely.db import attempt_repo, teacher_paper_repo, upload_repo
from lemely.db.attempt_repo import AttemptRepository, UploadDeletedError
from lemely.db.models.attempts import Attempt, Upload
from lemely.db.models.enums import Role, UploadStatus
from lemely.db.models.missing_pages import FeatureSwitch, MarkingGeneration, ResultPublication
from lemely.db.models.ops import ReviewQueueItem
from lemely.db.models.teacher_papers import TeacherPaper
from lemely.db.teacher_paper_repo import TeacherPaperDeletedError, TeacherPaperRepository
from lemely.db.upload_repo import RunClaimLostError, StudentUploadRepository
from tests.b8_s2_fixtures import (
    assert_cleared,
    generation,
    index_of,
    make_generation,
    make_publication,
    publication,
    recorded_sql,
    without_feature_statements,
)
from tests.marking_fixtures import (  # noqa: F401
    pg_sessionmaker,
    seed_teacher_paper,
    seed_upload,
    seed_user,
)
from tests.test_attempt_repo import _report as student_report
from tests.test_teacher_paper_repo import _report as teacher_report

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session, sessionmaker

STALE = timedelta(minutes=20)
PARTIAL_KINDS = ("partial", "unverified_completeness")


# --- a record with feature rows, either role -------------------------------------


@dataclass
class Rows:
    """The feature rows seeded on one record, and what each should become."""

    current: uuid.UUID
    draft: uuid.UUID
    claimed: uuid.UUID
    side: uuid.UUID
    held: uuid.UUID
    live_publication: uuid.UUID
    old_publication: uuid.UUID
    official: uuid.UUID | None = None
    official_publication: uuid.UUID | None = None


def _seed_rows(
    sm: sessionmaker[Session],
    *,
    record: dict[str, uuid.UUID],
    student: uuid.UUID,
    approver: uuid.UUID,
    authority: str,
    current_scope: str = "partial",
    lease: str = "acquired",
    attempt: int = 0,
    with_official: bool = False,
) -> Rows:
    base: dict[str, Any] = {**record}
    if "upload" in record:
        base["run_attempt"] = attempt
    current = make_generation(sm, state="current", number=1, scope=current_scope, **base)
    draft = make_generation(sm, state="draft", number=2, **base)
    claimed = make_generation(sm, state="claimed", number=3, lease=lease, **base)
    side = make_generation(sm, state="draft", number=4, lane="side", **base)
    held = make_generation(sm, state="held", number=5, **base)
    live = make_publication(sm, current, student=student, approver=approver, authority=authority)
    old = make_publication(
        sm,
        current,
        student=student,
        approver=approver,
        authority=authority,
        retired_at=sa.func.now(),
        retire_reason="replaced",
    )
    rows = Rows(current, draft, claimed, side, held, live, old)
    if with_official:
        rows.official = make_generation(
            sm,
            state="current",
            number=6,
            scope="complete",
            origin="imported",
            pins_verified=False,
            **base,
        )
        rows.official_publication = make_publication(
            sm, rows.official, student=student, approver=approver, authority="batch_release"
        )
    return rows


def _assert_retired(sm: sessionmaker[Session], rows: Rows) -> None:
    """The R1 expectation: read straight from the tables, no reader involved."""
    current = generation(sm, rows.current)
    assert current.state == "replaced"
    assert current.report == {"total": 40}  # a replaced result keeps what it was
    for gone in (rows.draft, rows.claimed):
        row = generation(sm, gone)
        assert row.state == "superseded"
        assert_cleared(row)
        assert row.finished_at is not None
    live = publication(sm, rows.live_publication)
    assert live.retired_at is not None
    assert live.retire_reason == "official_result"
    assert live.retired_lease is None

    # What this must not touch.
    assert generation(sm, rows.side).state == "draft"
    assert generation(sm, rows.side).report == {"total": 40}
    assert generation(sm, rows.held).state == "held"
    older = publication(sm, rows.old_publication)
    assert older.retire_reason == "replaced"
    if rows.official is not None:
        assert generation(sm, rows.official).state == "current"
        assert generation(sm, rows.official).report == {"total": 40}
    if rows.official_publication is not None:
        assert publication(sm, rows.official_publication).retired_at is None


# --- teacher finish --------------------------------------------------------------


class TeacherWorld:
    def __init__(self, sm: sessionmaker[Session], **paper: Any) -> None:
        self.sm = sm
        self.teacher = seed_user(sm, Role.teacher)
        self.student = seed_user(sm, Role.student)
        self.repo = TeacherPaperRepository(sm, stale_after=timedelta(seconds=900))
        self.paper = seed_teacher_paper(sm, self.teacher, status=UploadStatus.processing, **paper)

    def rows(self, **options: Any) -> Rows:
        return _seed_rows(
            self.sm,
            record={"paper": self.paper},
            student=self.student,
            approver=self.teacher,
            authority="teacher_publish",
            **options,
        )

    def finish(self) -> None:
        self.repo.finish(self.paper, teacher_report(), run_token=self.repo.run_token(self.paper))

    def status(self) -> UploadStatus:
        with self.sm() as session:
            return session.execute(
                sa.select(TeacherPaper.status).where(TeacherPaper.id == self.paper)
            ).scalar_one()

    def official_rows(self) -> dict[str, Any]:
        """Everything an ordinary finish writes, without ids or clocks."""
        with self.sm() as session:
            paper = session.get(TeacherPaper, self.paper)
            assert paper is not None
            items = session.execute(
                sa.select(
                    ReviewQueueItem.question_id, ReviewQueueItem.reason, ReviewQueueItem.status
                )
                .where(ReviewQueueItem.teacher_paper_id == self.paper)
                .order_by(ReviewQueueItem.question_id, ReviewQueueItem.reason)
            ).all()
            attempts = session.scalar(sa.select(sa.func.count()).select_from(Attempt))
            return {
                "status": paper.status,
                "report": paper.report_json,
                "error": paper.error,
                "progress": (paper.progress_index, paper.progress_total),
                "review": [tuple(map(str, row)) for row in items],
                "attempts": attempts,
            }


@pytest.mark.parametrize("current_scope", PARTIAL_KINDS)
@pytest.mark.parametrize("lease", ["acquired", "expired", "queued"])
def test_teacher_finish_retires_the_main_feature_rows(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    current_scope: str,
    lease: str,
) -> None:
    world = TeacherWorld(pg_sessionmaker)
    rows = world.rows(current_scope=current_scope, lease=lease, with_official=True)
    world.finish()
    assert world.status() == UploadStatus.complete  # the official result still commits
    _assert_retired(pg_sessionmaker, rows)


def test_a_regrade_finish_leaves_the_retired_rows_as_they_are(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    world = TeacherWorld(pg_sessionmaker)
    rows = world.rows()
    world.finish()
    first = publication(pg_sessionmaker, rows.live_publication).retired_at
    world.finish()
    _assert_retired(pg_sessionmaker, rows)
    assert publication(pg_sessionmaker, rows.live_publication).retired_at == first


def test_teacher_finish_on_a_deleted_paper_retires_nothing(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """A finish that fails does not retire an earlier result (v17 §4.2)."""
    sm = pg_sessionmaker
    world = TeacherWorld(sm)
    rows = world.rows()
    with sm.begin() as session:
        session.execute(
            sa.update(TeacherPaper)
            .where(TeacherPaper.id == world.paper)
            .values(deleted_at=sa.func.now())
        )
    with pytest.raises(TeacherPaperDeletedError):
        world.finish()
    assert generation(sm, rows.current).state == "current"
    assert generation(sm, rows.claimed).state == "claimed"
    assert publication(sm, rows.live_publication).retired_at is None


def test_teacher_finish_takes_the_locks_in_the_v17_order(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """Paper, then its generations by id, then the review rows, publications last."""
    world = TeacherWorld(pg_sessionmaker)
    world.rows()
    with recorded_sql(pg_sessionmaker) as statements:
        world.finish()
    paper_lock = index_of(statements, "from teacher_papers", "for update")
    generations_lock = index_of(statements, "from marking_generations", "for update")
    review_delete = index_of(statements, "delete from review_queue")
    publications = index_of(statements, "update result_publications")
    assert "order by marking_generations.id" in statements[generations_lock]
    assert paper_lock < generations_lock < review_delete < publications


# --- off path (m8), teacher ------------------------------------------------------


def test_teacher_finish_reads_no_switch_with_the_feature_off_or_absent(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    with sm.begin() as session:  # the switch is off, and the second one has no row at all
        session.add(FeatureSwitch(name="missing_pages", enabled=False, epoch=3))
    world = TeacherWorld(sm)
    rows = world.rows()
    with recorded_sql(sm) as statements:
        world.finish()
    assert not [s for s in statements if "feature_switches" in s]
    _assert_retired(sm, rows)  # and it still retires: these statements do not wait for a switch


def test_teacher_finish_with_an_empty_feature_table_matches_a_run_without_retirement(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same locks, same official rows, only the two feature tables' statements added."""
    sm = pg_sessionmaker
    real, control = TeacherWorld(sm), TeacherWorld(sm)
    with recorded_sql(sm) as with_retirement:
        real.finish()
    with monkeypatch.context() as patched:
        patched.setattr(teacher_paper_repo, "retire_feature_generations_in", lambda *a, **k: None)
        patched.setattr(teacher_paper_repo, "retire_partial_publications_in", lambda *a, **k: None)
        with recorded_sql(sm) as without_retirement:
            control.finish()
    assert real.official_rows() == control.official_rows()
    assert real.official_rows()["status"] == UploadStatus.complete
    assert without_feature_statements(with_retirement) == without_retirement
    assert len(with_retirement) > len(without_retirement)  # the control really ran without them


def _refuse_updates_to(sm: sessionmaker[Session], table: str) -> None:
    """Make any update of ``table`` fail like a statement timeout or a database fault."""
    with sm.begin() as session:
        session.execute(
            sa.text(
                f"CREATE FUNCTION refuse_{table}_update() RETURNS trigger LANGUAGE plpgsql AS "
                f"$$ BEGIN RAISE EXCEPTION '{table} is unavailable'; END $$"
            )
        )
        session.execute(
            sa.text(
                f"CREATE TRIGGER refuse_{table}_update BEFORE UPDATE ON {table} "
                f"FOR EACH ROW EXECUTE FUNCTION refuse_{table}_update()"
            )
        )


def _allow_updates_to(sm: sessionmaker[Session], table: str) -> None:
    with sm.begin() as session:
        session.execute(sa.text(f"DROP TRIGGER refuse_{table}_update ON {table}"))
        session.execute(sa.text(f"DROP FUNCTION refuse_{table}_update()"))


@pytest.mark.parametrize("table", ["marking_generations", "result_publications"])
def test_a_failing_retirement_fails_the_teacher_finish(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    table: str,
) -> None:
    sm = pg_sessionmaker
    world = TeacherWorld(sm)
    rows = world.rows()
    _refuse_updates_to(sm, table)
    try:
        with pytest.raises(DBAPIError):
            world.finish()
    finally:
        _allow_updates_to(sm, table)
    assert world.status() == UploadStatus.processing  # nothing of the finish committed
    assert world.official_rows()["report"] is None
    assert generation(sm, rows.current).state == "current"
    assert publication(sm, rows.live_publication).retired_at is None


# --- student persist -------------------------------------------------------------


class StudentWorld:
    """A student upload with a run in flight.

    By default the run is a missing-pages main claim (``claim_run_in``: the claim token plus a
    progress attempt). ``ordinary_claim`` makes it an ordinary run (``claim_run``: the token alone,
    no progress attempt), the run every paper had before the feature.
    """

    def __init__(self, sm: sessionmaker[Session], *, ordinary_claim: bool = False) -> None:
        self.sm = sm
        self.owner = seed_user(sm, Role.student)
        self.upload = seed_upload(sm, self.owner)
        if ordinary_claim:
            assert StudentUploadRepository(sm).claim_run(self.upload, stale_after=STALE)
        else:
            with sm.begin() as session:
                assert upload_repo.claim_run_in(session, self.upload, stale_after=STALE) == 1
        self.attempt_number: int = 1
        self.attempts = AttemptRepository(sm)

    def token(self) -> datetime:
        """The claim token of the run in flight: what ``complete_run_in`` is fenced by."""
        with self.sm() as session:
            token = session.execute(
                sa.select(Upload.run_started_at).where(Upload.id == self.upload)
            ).scalar_one()
        assert token is not None
        return token

    def fence(self, token: datetime) -> Callable[[Session, uuid.UUID], None]:
        """The ``before_commit`` the worker hands ``persist_correction``: finish only while held."""

        def hold(session: Session, _attempt_id: uuid.UUID) -> None:
            StudentUploadRepository(self.sm).complete_run_in(session, self.upload, token)

        return hold

    def take_over(self) -> None:
        """The run goes quiet past the clock and a later claim stamps the upload again."""
        with self.sm.begin() as session:
            session.execute(
                sa.update(Upload)
                .where(Upload.id == self.upload)
                .values(updated_at=sa.func.now() - 2 * STALE)
            )
        assert StudentUploadRepository(self.sm).claim_run(self.upload, stale_after=STALE)

    def rows(self, **options: Any) -> Rows:
        return _seed_rows(
            self.sm,
            record={"upload": self.upload},
            student=self.owner,
            approver=self.owner,
            authority="owner_consent",
            attempt=self.attempt_number,
            **options,
        )

    def persist(self, **over: Any) -> uuid.UUID:
        args: dict[str, Any] = {
            "user_id": str(self.owner),
            "report": student_report(),
            "upload_id": self.upload,
        }
        args.update(over)
        return self.attempts.persist_correction(**args)

    def official_rows(self) -> dict[str, Any]:
        with self.sm() as session:
            attempts = session.execute(
                sa.select(
                    Attempt.awarded_marks,
                    Attempt.maximum_marks,
                    Attempt.percentage,
                    Attempt.grade,
                    Attempt.origin,
                ).where(Attempt.upload_id == self.upload)
            ).all()
            items = session.execute(
                sa.select(
                    ReviewQueueItem.question_id, ReviewQueueItem.reason, ReviewQueueItem.status
                )
                .join(Attempt, Attempt.id == ReviewQueueItem.attempt_id)
                .where(Attempt.upload_id == self.upload)
                .order_by(ReviewQueueItem.question_id, ReviewQueueItem.reason)
            ).all()
        return {
            "attempts": [tuple(map(str, row)) for row in attempts],
            "review": [tuple(map(str, row)) for row in items],
        }


def test_student_persist_retires_the_main_feature_rows(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    world = StudentWorld(sm)
    rows = world.rows()
    attempt_id = world.persist()
    with sm() as session:
        assert session.get(Attempt, attempt_id) is not None  # the official result commits
        # No partial survives as current beside the real attempt.
        assert not session.scalars(
            sa.select(MarkingGeneration.id).where(
                MarkingGeneration.upload_id == world.upload,
                MarkingGeneration.lane == "main",
                MarkingGeneration.state == "current",
            )
        ).all()
    _assert_retired(sm, rows)


@pytest.mark.parametrize("current_scope", PARTIAL_KINDS)
@pytest.mark.parametrize("lease", ["acquired", "expired", "queued"])
def test_student_persist_retires_whatever_the_partial_and_claim_looked_like(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    current_scope: str,
    lease: str,
) -> None:
    world = StudentWorld(pg_sessionmaker)
    rows = world.rows(current_scope=current_scope, lease=lease)
    world.persist()
    _assert_retired(pg_sessionmaker, rows)


def test_student_persist_after_an_ordinary_claim_retires_too(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """A run that holds no progress attempt (an ordinary claim) retires the feature rows as well.

    Before the claim token fenced a student's run this was "a persist without a ``run_attempt``".
    """
    world = StudentWorld(pg_sessionmaker, ordinary_claim=True)
    rows = world.rows()
    world.persist()
    _assert_retired(pg_sessionmaker, rows)


def test_a_fenced_student_persist_retires_when_it_still_holds_the_claim(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    world = StudentWorld(pg_sessionmaker)
    rows = world.rows()
    world.persist(before_commit=world.fence(world.token()))
    _assert_retired(pg_sessionmaker, rows)


def test_a_refused_student_persist_retires_nothing(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    world = StudentWorld(sm)
    rows = world.rows()
    superseded = world.token()
    world.take_over()  # a later claim holds the upload: the run's token no longer matches
    assert world.token() != superseded
    with pytest.raises(RunClaimLostError):
        world.persist(before_commit=world.fence(superseded))
    assert generation(sm, rows.current).state == "current"
    assert generation(sm, rows.claimed).state == "claimed"
    assert publication(sm, rows.live_publication).retired_at is None
    with sm.begin() as session:
        session.execute(
            sa.text("UPDATE uploads SET deleted_at = now() WHERE id = :id"), {"id": world.upload}
        )
    with pytest.raises(UploadDeletedError):
        world.persist()
    assert generation(sm, rows.current).state == "current"
    assert publication(sm, rows.live_publication).retired_at is None


def test_student_persist_takes_the_locks_in_the_v17_order(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """Upload, generations by id, then the attempt, publications last.

    The progress row is not taken: ``persist_correction`` fences its run by the claim token
    (``complete_run_in``) and never by a progress attempt. A claim, which does take the progress row
    first, still orders before every one of these locks.
    """
    world = StudentWorld(pg_sessionmaker)
    world.rows()
    with recorded_sql(pg_sessionmaker) as statements:
        world.persist()
    assert not [s for s in statements if "from marking_progress" in s and "for update" in s]
    upload_lock = index_of(statements, "from uploads", "for update")
    generations_lock = index_of(statements, "from marking_generations", "for update")
    attempt_insert = index_of(statements, "insert into attempts")
    publications = index_of(statements, "update result_publications")
    assert "order by marking_generations.id" in statements[generations_lock]
    assert upload_lock < generations_lock < attempt_insert < publications


# --- off path (m8), student ------------------------------------------------------


def test_student_persist_reads_no_switch_with_the_feature_off_or_absent(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    sm = pg_sessionmaker
    with sm.begin() as session:
        session.add(FeatureSwitch(name="missing_pages", enabled=False, epoch=3))
    world = StudentWorld(sm)
    rows = world.rows()
    with recorded_sql(sm) as statements:
        world.persist()
    assert not [s for s in statements if "feature_switches" in s]
    _assert_retired(sm, rows)


def test_student_persist_with_an_empty_feature_table_matches_a_run_without_retirement(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sm = pg_sessionmaker
    real, control = StudentWorld(sm), StudentWorld(sm)
    with recorded_sql(sm) as with_retirement:
        real.persist()
    with monkeypatch.context() as patched:
        patched.setattr(attempt_repo, "retire_feature_generations_in", lambda *a, **k: None)
        patched.setattr(attempt_repo, "retire_partial_publications_in", lambda *a, **k: None)
        with recorded_sql(sm) as without_retirement:
            control.persist()
    assert real.official_rows() == control.official_rows()
    assert real.official_rows()["attempts"]
    assert without_feature_statements(with_retirement) == without_retirement
    assert len(with_retirement) > len(without_retirement)


def test_a_persist_with_no_upload_sends_no_feature_statement(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """No upload, no record to retire for: the ordinary path is untouched."""
    sm = pg_sessionmaker
    owner = seed_user(sm, Role.student)
    with recorded_sql(sm) as statements:
        AttemptRepository(sm).persist_correction(user_id=str(owner), report=student_report())
    assert statements
    assert without_feature_statements(statements) == statements


@pytest.mark.parametrize("table", ["marking_generations", "result_publications"])
def test_a_failing_retirement_fails_the_student_persist(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
    table: str,
) -> None:
    sm = pg_sessionmaker
    world = StudentWorld(sm)
    rows = world.rows()
    _refuse_updates_to(sm, table)
    try:
        with pytest.raises(DBAPIError):
            world.persist()
    finally:
        _allow_updates_to(sm, table)
    assert world.official_rows()["attempts"] == []  # the attempt did not commit
    assert generation(sm, rows.current).state == "current"
    assert publication(sm, rows.live_publication).retired_at is None


def test_the_fixtures_alone_do_not_retire_anything(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    """The control for the R1 tests: the seeded rows start live, so a pass means a write ran."""
    sm = pg_sessionmaker
    world = StudentWorld(sm)
    rows = world.rows()
    assert generation(sm, rows.current).state == "current"
    assert generation(sm, rows.draft).state == "draft"
    assert generation(sm, rows.claimed).state == "claimed"
    assert publication(sm, rows.live_publication).retired_at is None
    with sm() as session:
        assert (
            session.scalar(sa.select(sa.func.count()).select_from(ResultPublication)) == 2
        )  # the live one and the already retired one
