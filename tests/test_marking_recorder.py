"""ProgressRecorder mirrors bus events onto the progress row (redesign L6)."""

from __future__ import annotations

import threading
import uuid
from unittest.mock import patch

import pytest
import structlog.testing
from sqlalchemy.orm import Session, sessionmaker

from lemely.db.marking_progress_repo import MarkingProgressRepository
from lemely.runtime.events import Event, EventType, bus, current_run_id
from lemely.web.services.marking_progress import ProgressRecorder
from tests.marking_fixtures import pg_sessionmaker  # noqa: F401


@pytest.fixture
def repo(pg_sessionmaker: sessionmaker[Session]) -> MarkingProgressRepository:  # noqa: F811
    return MarkingProgressRepository(pg_sessionmaker)


def _event(t: EventType, **payload: object) -> Event:
    return Event(t, payload, run_id="student:x")


def test_apply_maps_each_event(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    attempt = repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2"], attempt=attempt)
    rec = ProgressRecorder(repo, pid, scope="student:x", attempt=attempt)
    try:
        rec.apply(_event(EventType.EXTRACTION_QUEUED, message="wait"))
        assert repo.get(pid).stage == "queued"  # type: ignore[union-attr]
        rec.apply(_event(EventType.EXTRACTION_DEQUEUED))
        assert repo.get(pid).stage == "extract"  # type: ignore[union-attr]
        rec.apply(
            _event(
                EventType.MARKING_PROGRESS, question_id="1", marker_source="blank", index=0, total=2
            )
        )
        snap = repo.get(pid)
        assert snap is not None
        assert snap.stage == "mark"
        # L6 never fabricates blank: the flag stays None until L12 supplies it.
        assert snap.questions[0].state == "done"
        assert snap.questions[0].blank is None
        rec.apply(_event(EventType.MARKING_PROGRESS, phase="complete", awarded=1, max_marks=2))
        assert repo.get(pid).stage == "done"  # type: ignore[union-attr]
        rec.apply(_event(EventType.GEMINI_CALL_START))  # ignored
    finally:
        rec.stop()


def test_thread_drains_scoped_events_before_stopping(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    attempt = repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2"], attempt=attempt)
    token = current_run_id.set("student:scoped")
    try:
        rec = ProgressRecorder(
            repo, pid, scope="student:scoped", attempt=attempt, poll_seconds=0.01
        ).start()
        bus.publish(EventType.MARKING_PROGRESS, question_id="1", index=0, total=2)
        bus.publish(EventType.MARKING_PROGRESS, question_id="2", index=1, total=2)
        rec.stop()
    finally:
        current_run_id.reset(token)
    snap = repo.get(pid)
    assert snap is not None
    assert snap.done == 2


def test_other_runs_do_not_leak_in(repo: MarkingProgressRepository) -> None:
    pid = uuid.uuid4()
    attempt = repo.reset(pid, owner_kind="student")
    rec = ProgressRecorder(
        repo, pid, scope="student:mine", attempt=attempt, poll_seconds=0.01
    ).start()
    token = current_run_id.set("student:theirs")
    try:
        bus.publish(EventType.MARKING_PROGRESS, question_id="9", index=0, total=1)
    finally:
        current_run_id.reset(token)
        rec.stop()
    assert repo.get(pid).questions == ()  # type: ignore[union-attr]


def test_an_older_runs_recorder_cannot_write_into_a_newer_run(
    repo: MarkingProgressRepository,
) -> None:
    """A second ``reset`` raises the attempt; the first run's recorder is then fenced off."""
    pid = uuid.uuid4()
    old_attempt = repo.reset(pid, owner_kind="student")
    rec = ProgressRecorder(repo, pid, scope="student:x", attempt=old_attempt)
    new_attempt = repo.reset(pid, owner_kind="student")
    assert new_attempt > old_attempt
    try:
        rec.apply(_event(EventType.EXTRACTION_QUEUED, message="wait"))
        rec.apply(_event(EventType.MARKING_PROGRESS, question_id="1", index=0, total=1))
        rec.apply(_event(EventType.MARKING_PROGRESS, phase="complete"))
    finally:
        rec.stop()
    snap = repo.get(pid)
    assert snap is not None
    assert snap.attempt == new_attempt
    assert snap.stage is None
    assert snap.questions == ()


def test_stop_is_idempotent(repo: MarkingProgressRepository) -> None:
    """The run stops the recorder in its error path and again in ``finally``."""
    pid = uuid.uuid4()
    attempt = repo.reset(pid, owner_kind="student")
    rec = ProgressRecorder(repo, pid, scope="student:x", attempt=attempt, poll_seconds=0.01).start()
    with patch.object(bus, "unsubscribe_queue", wraps=bus.unsubscribe_queue) as unsubscribe:
        rec.stop()
        rec.stop()
    assert unsubscribe.call_count == 1


def test_stop_on_a_recorder_that_never_started_applies_what_is_queued(
    repo: MarkingProgressRepository,
) -> None:
    pid = uuid.uuid4()
    attempt = repo.reset(pid, owner_kind="student")
    rec = ProgressRecorder(repo, pid, scope="student:never", attempt=attempt)
    token = current_run_id.set("student:never")
    try:
        bus.publish(EventType.MARKING_PROGRESS, question_id="1", index=0, total=1)
    finally:
        current_run_id.reset(token)
    rec.stop()
    rec.stop()
    snap = repo.get(pid)
    assert snap is not None
    assert snap.done == 1


def test_stop_logs_when_the_recorder_outlives_its_join(repo: MarkingProgressRepository) -> None:
    """A write that outlasts ``stop`` is visible in the log, not silently raced."""
    pid = uuid.uuid4()
    attempt = repo.reset(pid, owner_kind="student")
    rec = ProgressRecorder(
        repo,
        pid,
        scope="student:slow",
        attempt=attempt,
        poll_seconds=0.01,
        stop_timeout_seconds=0.05,
    )
    entered = threading.Event()
    release = threading.Event()

    def stuck_apply(_event: Event) -> None:
        entered.set()
        release.wait(10)

    token = current_run_id.set("student:slow")
    try:
        with patch.object(rec, "apply", side_effect=stuck_apply):
            rec.start()
            bus.publish(EventType.MARKING_PROGRESS, question_id="1", index=0, total=1)
            assert entered.wait(5), "the recorder never picked the event up"
            with structlog.testing.capture_logs() as logs:
                rec.stop()
    finally:
        current_run_id.reset(token)
        release.set()
        rec._thread.join(5)
    assert [e["event"] for e in logs if e["log_level"] == "warning"] == [
        "marking_progress_recorder_stop_timed_out"
    ]
