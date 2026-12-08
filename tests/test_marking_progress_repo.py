"""Marking progress repository and ETA (redesign L6)."""

from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.marking_progress_repo import MarkingProgressRepository, QuestionState
from lemely.db.models.marking import MarkingProgress
from lemely.web.services.marking_progress import estimate_eta_seconds
from tests.marking_fixtures import pg_sessionmaker  # noqa: F401


@pytest.fixture
def repo(pg_sessionmaker: sessionmaker[Session]) -> MarkingProgressRepository:  # noqa: F811
    return MarkingProgressRepository(pg_sessionmaker)


def test_get_unknown_is_none(repo: MarkingProgressRepository) -> None:
    assert repo.get(uuid.uuid4()) is None


def test_reset_creates_an_empty_row(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="student")
    snap = repo.get(pid)
    assert snap is not None
    assert (snap.owner_kind, snap.stage, snap.questions, snap.done) == ("student", None, (), 0)


def test_seed_then_mark_keeps_scheme_order(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2a", "2b", "3"])
    repo.mark_question(pid, "2a")
    repo.mark_question(pid, "1", blank=True)
    snap = repo.get(pid)
    assert snap is not None
    assert snap.questions == (
        QuestionState("1", "done", True),
        QuestionState("2a", "done", None),
        QuestionState("2b", "waiting", None),
        QuestionState("3", "waiting", None),
    )
    assert snap.done == 2 and snap.stage == "mark" and snap.mark_started_at is not None


def test_mark_unknown_question_appends(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="teacher")
    repo.mark_question(pid, "7")
    snap = repo.get(pid)
    assert snap is not None and snap.questions == (QuestionState("7", "done", None),)


def test_reset_clears_a_previous_run(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1"])
    repo.mark_question(pid, "1")
    repo.reset(pid, owner_kind="student")
    snap = repo.get(pid)
    assert snap is not None and snap.questions == () and snap.mark_started_at is None


def test_stop_current_marks_first_waiting_only_while_marking(
    repo: MarkingProgressRepository,
) -> None:
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2", "3"])
    repo.stop_current(pid)
    assert [q.state for q in repo.get(pid).questions] == ["waiting"] * 3  # type: ignore[union-attr]
    repo.mark_question(pid, "1")
    repo.stop_current(pid)
    assert [q.state for q in repo.get(pid).questions] == ["done", "stopped", "waiting"]  # type: ignore[union-attr]


def test_a_late_write_leaves_a_stopped_tile_alone(repo: MarkingProgressRepository) -> None:
    """The recorder can outlive its stop; its late write must not revive the stopped tile."""
    pid = uuid.uuid4()
    attempt = repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2", "3"], attempt=attempt)
    repo.mark_question(pid, "1", attempt=attempt)
    repo.stop_current(pid, attempt=attempt)
    before = repo.get(pid)
    assert before is not None
    assert [q.state for q in before.questions] == ["done", "stopped", "waiting"]

    repo.mark_question(pid, "2", blank=True, attempt=attempt)

    after = repo.get(pid)
    assert after is not None
    assert after.questions == before.questions
    assert (after.stage, after.mark_started_at) == (before.stage, before.mark_started_at)


def test_set_missing(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["8", "9"])
    repo.set_missing(pid, pages=[9, 9], question_ids=["9"])
    snap = repo.get(pid)
    assert snap is not None and snap.missing_pages == (9,)
    assert snap.questions[1] == QuestionState("9", "missing", None)


def test_set_stage_rejects_unknown(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="student")
    with pytest.raises(ValueError, match="stage"):
        repo.set_stage(pid, "parsing")


def test_writes_to_a_missing_row_are_ignored(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    repo.set_stage(pid, "extract")
    repo.seed_questions(pid, ["1", "2"])
    repo.mark_question(pid, "1")
    repo.stop_current(pid)
    repo.set_missing(pid, pages=[3], question_ids=["1"])
    repo.set_error(pid, "boom")
    assert repo.get(pid) is None


def test_mark_started_at_is_set_once(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2"])
    repo.mark_question(pid, "1")
    first = repo.get(pid)
    assert first is not None and first.mark_started_at is not None
    repo.mark_question(pid, "2")
    second = repo.get(pid)
    assert second is not None and second.mark_started_at == first.mark_started_at


def test_set_stage_mark_starts_the_clock_once(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="student")
    repo.set_stage(pid, "extract")
    snap = repo.get(pid)
    assert snap is not None and snap.stage == "extract" and snap.mark_started_at is None
    repo.set_stage(pid, "mark")
    started = repo.get(pid)
    assert started is not None and started.stage == "mark" and started.mark_started_at is not None
    repo.set_stage(pid, "mark")
    again = repo.get(pid)
    assert again is not None and again.mark_started_at == started.mark_started_at


def test_begin_attempt_rejects_an_unknown_stage(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    with pytest.raises(ValueError, match="stage"):
        repo.begin_attempt(pid, owner_kind="student", stage="parsing")
    assert repo.get(pid) is None


def test_begin_attempt_clears_the_clock_and_missing_pages(
    repo: MarkingProgressRepository,
) -> None:
    pid = uuid.uuid4()
    repo.begin_attempt(pid, owner_kind="student", stage="queued")
    repo.seed_questions(pid, ["1", "2"])
    repo.set_stage(pid, "mark")
    repo.set_missing(pid, pages=[4], question_ids=["2"])
    before = repo.get(pid)
    assert before is not None and before.mark_started_at is not None
    assert before.missing_pages == (4,)
    repo.begin_attempt(pid, owner_kind="student", stage="queued")
    snap = repo.get(pid)
    assert snap is not None
    assert (snap.mark_started_at, snap.missing_pages, snap.questions) == (None, (), ())


def test_reset_and_begin_attempt_keep_the_existing_owner_kind(
    repo: MarkingProgressRepository,
) -> None:
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="student")
    repo.reset(pid, owner_kind="teacher")
    snap = repo.get(pid)
    assert snap is not None and snap.owner_kind == "student"
    repo.begin_attempt(pid, owner_kind="teacher", stage="queued")
    snap = repo.get(pid)
    assert snap is not None and snap.owner_kind == "student"


def test_a_writer_from_an_older_attempt_changes_nothing(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    old = repo.begin_attempt(pid, owner_kind="student", stage="queued")
    new = repo.begin_attempt(pid, owner_kind="student", stage="queued")
    assert new == old + 1
    repo.seed_questions(pid, ["1", "2"], attempt=new)
    repo.set_stage(pid, "mark")
    before = repo.get(pid)
    repo.seed_questions(pid, ["9"], attempt=old)
    repo.mark_question(pid, "1", blank=True, attempt=old)
    repo.stop_current(pid, attempt=old)
    repo.set_missing(pid, pages=[5], question_ids=["2"], attempt=old)
    assert repo.get(pid) == before
    repo.mark_question(pid, "1", attempt=new)
    repo.set_missing(pid, pages=[5], question_ids=["2"], attempt=new)
    snap = repo.get(pid)
    assert snap is not None
    assert snap.questions == (QuestionState("1", "done", None), QuestionState("2", "missing", None))
    assert snap.missing_pages == (5,)
    repo.seed_questions(pid, ["1", "2", "3"])  # attempt omitted: the L12 signature still works
    repo.stop_current(pid)
    after = repo.get(pid)
    assert after is not None and [q.state for q in after.questions] == [
        "done",
        "missing",
        "stopped",
    ]


def _wait_for_row_lock_wait(sm: sessionmaker[Session], timeout: float = 10.0) -> bool:
    """Poll ``pg_stat_activity`` until a ``SELECT ... FOR UPDATE`` waits on a row lock."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with sm() as probe:
            waiting = probe.execute(
                sa.text(
                    "SELECT 1 FROM pg_stat_activity WHERE datname = current_database() "
                    "AND pid <> pg_backend_pid() AND wait_event_type = 'Lock' "
                    "AND query ILIKE '%for update%'"
                )
            ).first()
        if waiting is not None:
            return True
        time.sleep(0.02)
    return False


def test_mark_question_waits_for_the_row_lock_and_both_writes_survive(
    pg_sessionmaker: sessionmaker[Session],  # noqa: F811
) -> None:
    repo = MarkingProgressRepository(pg_sessionmaker)
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2", "3"])
    repo.set_stage(pid, "mark")
    errors: list[BaseException] = []

    def lagging_mark() -> None:
        try:
            repo.mark_question(pid, "1")
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=lagging_mark, daemon=True)
    with pg_sessionmaker.begin() as holder:
        row = holder.get(MarkingProgress, pid, with_for_update=True)
        assert row is not None
        worker.start()
        # A plain UPDATE would block too; only the worker's FOR UPDATE read waiting proves the lock.
        assert _wait_for_row_lock_wait(pg_sessionmaker), "worker never waited on the row lock"
        row.questions = [
            {**q, "state": "stopped"} if q["id"] == "2" else dict(q) for q in row.questions
        ]
    worker.join(timeout=10)
    assert not worker.is_alive() and errors == []
    snap = repo.get(pid)
    assert snap is not None
    assert [q.state for q in snap.questions] == ["done", "stopped", "waiting"]


def test_begin_attempt_counts_up_and_wipes_the_previous_run(
    repo: MarkingProgressRepository,
) -> None:
    pid = uuid.uuid4()
    assert repo.begin_attempt(pid, owner_kind="student", stage="queued") == 1
    repo.seed_questions(pid, ["1"])
    repo.mark_question(pid, "1")
    repo.set_error(pid, "Marking stopped.")
    assert repo.begin_attempt(pid, owner_kind="student", stage="queued") == 2
    snap = repo.get(pid)
    assert snap is not None
    assert (snap.attempt, snap.stage, snap.questions, snap.error) == (2, "queued", (), None)


def test_begin_attempt_without_a_stage_leaves_it_empty(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    repo.begin_attempt(pid, owner_kind="teacher", stage=None)
    snap = repo.get(pid)
    assert snap is not None and snap.stage is None and snap.owner_kind == "teacher"


def test_claim_delivery_is_once_per_retry_and_only_for_the_current_attempt(
    repo: MarkingProgressRepository,
) -> None:
    pid = uuid.uuid4()
    attempt = repo.begin_attempt(pid, owner_kind="student", stage="queued")
    assert repo.claim_delivery(pid, attempt=attempt, delivery=0) is True
    assert repo.claim_delivery(pid, attempt=attempt, delivery=0) is False
    assert repo.claim_delivery(pid, attempt=attempt, delivery=1) is True
    newer = repo.begin_attempt(pid, owner_kind="student", stage="queued")
    assert repo.claim_delivery(pid, attempt=attempt, delivery=2) is False
    assert repo.claim_delivery(pid, attempt=newer, delivery=0) is True
    assert repo.claim_delivery(uuid.uuid4(), attempt=1, delivery=0) is False


def test_reset_raises_the_attempt_and_clears_the_error(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    repo.begin_attempt(pid, owner_kind="student", stage="queued")
    repo.set_error(pid, "x" * 900)
    assert len(repo.get(pid).error or "") == 500  # type: ignore[union-attr]
    repo.reset(pid, owner_kind="student")
    snap = repo.get(pid)
    assert snap is not None and snap.attempt == 2 and snap.error is None


def test_reset_makes_earlier_writers_and_tasks_stale(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="student")
    before = repo.get(pid)
    assert before is not None and before.attempt == 1
    assert repo.claim_delivery(pid, attempt=1, delivery=0) is True
    repo.reset(pid, owner_kind="student")
    fresh = repo.get(pid)
    assert fresh is not None and fresh.attempt == 2
    # delivery was cleared: the new run's first delivery can claim it
    assert repo.claim_delivery(pid, attempt=2, delivery=0) is True
    repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2"], attempt=3)
    snap = repo.get(pid)
    repo.seed_questions(pid, ["9"], attempt=2)
    repo.mark_question(pid, "1", attempt=2)
    repo.set_stage(pid, "mark", attempt=2)
    repo.set_error(pid, "late", attempt=2)
    assert repo.claim_delivery(pid, attempt=2, delivery=5) is False
    assert repo.get(pid) == snap


def test_reset_returns_the_raised_attempt_so_later_writes_can_be_fenced(
    repo: MarkingProgressRepository,
) -> None:
    pid = uuid.uuid4()
    first = repo.reset(pid, owner_kind="student")
    assert first == 1
    second = repo.reset(pid, owner_kind="student")
    assert second == 2
    snap = repo.get(pid)
    assert snap is not None and snap.attempt == second
    repo.seed_questions(pid, ["1", "2"], attempt=second)
    before = repo.get(pid)
    repo.seed_questions(pid, ["9"], attempt=first)
    repo.mark_question(pid, "1", attempt=first)
    repo.set_stage(pid, "mark", attempt=first)
    repo.set_error(pid, "late", attempt=first)
    assert repo.get(pid) == before
    repo.mark_question(pid, "1", attempt=second)
    after = repo.get(pid)
    assert after is not None and after.questions[0] == QuestionState("1", "done", None)


def test_set_stage_and_set_error_from_an_older_attempt_change_nothing(
    repo: MarkingProgressRepository,
) -> None:
    pid = uuid.uuid4()
    old = repo.begin_attempt(pid, owner_kind="student", stage="queued")
    new = repo.begin_attempt(pid, owner_kind="student", stage="queued")
    before = repo.get(pid)
    repo.set_stage(pid, "done", attempt=old)
    repo.set_stage(pid, "no_scheme", attempt=old)
    repo.set_error(pid, "old run failed", attempt=old)
    assert repo.get(pid) == before
    repo.set_stage(pid, "scheme", attempt=new)
    repo.set_error(pid, "new run failed", attempt=new)
    snap = repo.get(pid)
    assert snap is not None and (snap.stage, snap.error) == ("scheme", "new run failed")
    repo.reset(pid, owner_kind="student")  # a new run starts clean: the failure is cleared
    repo.set_stage(pid, "extract")  # attempt omitted: the L12 signature still works
    repo.set_error(pid, "no attempt")
    after = repo.get(pid)
    assert after is not None and (after.stage, after.error) == ("extract", "no attempt")


def test_a_failed_run_is_frozen_against_late_stage_and_tile_writes(
    repo: MarkingProgressRepository,
) -> None:
    """``set_error`` is the terminal-failure fence: a write still in flight cannot undo it.

    A recorder whose ``stop`` timed out can deliver its first question write after the run
    has failed. Both writes lock the row, so whichever comes second sees the other: the
    error wins over a stage advance, and the next attempt clears it.
    """
    pid = uuid.uuid4()
    attempt = repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2"], attempt=attempt)
    repo.set_stage(pid, "extract", attempt=attempt)
    repo.set_error(pid, "Marking stopped.", attempt=attempt)

    repo.mark_question(pid, "1", attempt=attempt)  # the delayed first write
    repo.set_stage(pid, "mark", attempt=attempt)
    repo.set_stage(pid, "done")  # attempt omitted is fenced just the same

    snap = repo.get(pid)
    assert snap is not None
    assert snap.stage == "extract"
    assert [q.state for q in snap.questions] == ["waiting", "waiting"]
    assert snap.mark_started_at is None
    assert snap.error == "Marking stopped."

    fresh = repo.reset(pid, owner_kind="student")
    repo.mark_question(pid, "1", attempt=fresh)
    again = repo.get(pid)
    assert again is not None and again.stage == "mark" and again.error is None


def test_a_failed_run_can_still_label_its_stopped_tile(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    attempt = repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2"], attempt=attempt)
    repo.mark_question(pid, "1", attempt=attempt)
    repo.set_error(pid, "Marking stopped.", attempt=attempt)
    repo.stop_current(pid, attempt=attempt)
    snap = repo.get(pid)
    assert snap is not None
    assert [(q.id, q.state) for q in snap.questions] == [("1", "done"), ("2", "stopped")]


@pytest.mark.parametrize("finished", ["done", "no_scheme"])
def test_a_late_mark_question_does_not_reopen_a_finished_run(
    repo: MarkingProgressRepository, finished: str
) -> None:
    pid = uuid.uuid4()
    repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2"])
    repo.mark_question(pid, "1")
    repo.set_stage(pid, finished)
    repo.mark_question(pid, "2")  # a lagging recorder write
    snap = repo.get(pid)
    assert snap is not None and snap.stage == finished
    assert [q.state for q in snap.questions] == ["done", "done"]


@pytest.mark.parametrize("stage", [None, "queued", "scheme", "extract"])
def test_mark_question_moves_an_unfinished_run_to_mark(
    repo: MarkingProgressRepository, stage: str | None
) -> None:
    pid = uuid.uuid4()
    repo.begin_attempt(pid, owner_kind="student", stage=stage)
    repo.mark_question(pid, "1")
    snap = repo.get(pid)
    assert snap is not None and snap.stage == "mark" and snap.mark_started_at is not None


NOW = datetime(2026, 11, 15, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("done", "total", "started", "expected"),
    [
        (0, 14, NOW - timedelta(seconds=60), None),
        (1, 14, NOW - timedelta(seconds=60), None),
        (2, 14, None, None),
        (14, 14, NOW - timedelta(seconds=60), None),
        (2, None, NOW - timedelta(seconds=60), None),
        # mark_started_at is the first mark's clock, so ``done`` marks span ``done - 1``
        # intervals: 160 s / 7 intervals * 6 left = 137 (dividing by 8 said 120).
        (8, 14, NOW - timedelta(seconds=160), 137),
        (2, 5, NOW - timedelta(seconds=10), 30),
        (3, 14, NOW - timedelta(seconds=20), 110),
        (2, 3, NOW - timedelta(seconds=1), 1),
    ],
)
def test_eta(done: int, total: int | None, started: datetime | None, expected: int | None) -> None:
    assert (
        estimate_eta_seconds(done=done, total=total, mark_started_at=started, now=NOW) == expected
    )
