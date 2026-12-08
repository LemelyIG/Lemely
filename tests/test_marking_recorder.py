"""ProgressRecorder mirrors bus events onto the progress row (redesign L6)."""

from __future__ import annotations

import tempfile
import threading
import uuid
from unittest.mock import patch

import pytest
import structlog.testing
from sqlalchemy.orm import Session, sessionmaker

from lemely.core.schemas import ExtractedAnswers
from lemely.db.marking_progress_repo import MarkingProgressRepository
from lemely.io.correction_ai import correct_paper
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
        # A written answer left empty (skipped as blank, no model call) lights the Blank tile.
        assert snap.questions[0].state == "done"
        assert snap.questions[0].blank is True
        rec.apply(_event(EventType.MARKING_PROGRESS, phase="complete", awarded=1, max_marks=2))
        assert repo.get(pid).stage == "done"  # type: ignore[union-attr]
        rec.apply(_event(EventType.GEMINI_CALL_START))  # ignored
    finally:
        rec.stop()


@pytest.mark.parametrize(
    ("marker_source", "blank"),
    [
        ("blank", True),
        # An unanswered MCQ is "deterministic": an unread bubble can look empty, so it stays in
        # review rather than becoming a blank tile (owner decision 53). So do the rest.
        ("deterministic", False),
        ("ai", False),
        ("dropped", False),
        ("missing", False),
        (None, None),  # a frame that says nothing about its source says nothing about blank
    ],
)
def test_blank_comes_from_the_frames_marker_source(
    repo: MarkingProgressRepository, marker_source: str | None, blank: bool | None
) -> None:
    pid = uuid.uuid4()
    attempt = repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1"], attempt=attempt)
    rec = ProgressRecorder(repo, pid, scope="student:x", attempt=attempt)
    try:
        payload: dict[str, object] = {"question_id": "1", "index": 1, "total": 1}
        if marker_source is not None:
            payload["marker_source"] = marker_source
        rec.apply(_event(EventType.MARKING_PROGRESS, **payload))
    finally:
        rec.stop()
    snap = repo.get(pid)
    assert snap is not None
    assert (snap.questions[0].state, snap.questions[0].blank) == ("done", blank)


def test_a_real_marking_run_lights_blank_for_the_written_leaf_only(
    repo: MarkingProgressRepository,
) -> None:
    """``correct_paper``'s own frames, through a live recorder: no model call, no stand-in frames.

    The paper has an unanswered MCQ (``1``) and a written leaf with no answer at all (``2``).
    """
    from tests.test_correction_ai import _client_with_seq, _hybrid_paper_mark_scheme

    pid = uuid.uuid4()
    attempt = repo.reset(pid, owner_kind="student")
    repo.seed_questions(pid, ["1", "2"], attempt=attempt)
    scope = "student:real-run"
    token = current_run_id.set(scope)
    rec = ProgressRecorder(repo, pid, scope=scope, attempt=attempt, poll_seconds=0.01).start()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            correct_paper(
                mark_scheme=_hybrid_paper_mark_scheme(),
                extracted_answers=ExtractedAnswers(
                    paper_id="test", source_scan="scan.png", answers=[]
                ),
                gemini_client=_client_with_seq(tmp, []),
                mcq_only=False,
            )
    finally:
        rec.stop()
        current_run_id.reset(token)
    snap = repo.get(pid)
    assert snap is not None
    assert [(q.id, q.state, q.blank) for q in snap.questions] == [
        ("1", "done", False),
        ("2", "done", True),
    ]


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
