"""Marking progress: ETA and the recorder that mirrors a run onto its row (redesign L6)."""

from __future__ import annotations

import queue
import threading
from typing import TYPE_CHECKING

import structlog

from lemely.db.marking_progress_repo import MarkingProgressRepository
from lemely.db.session import get_sessionmaker
from lemely.runtime.events import Event, EventType, bus
from lemely.web.deps import get_settings

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

log = structlog.get_logger(__name__)


def estimate_eta_seconds(
    *, done: int, total: int | None, mark_started_at: datetime | None, now: datetime
) -> int | None:
    """Estimate seconds remaining from this run's pace when enough data exists.

    ``mark_started_at`` is the clock of the *first* mark, so ``done`` marks span only
    ``done - 1`` intervals: dividing by ``done`` would overstate the pace and
    understate the time left.
    """
    if mark_started_at is None or total is None or total <= 0 or done < 2 or done >= total:
        return None
    elapsed = (now - mark_started_at).total_seconds()
    if elapsed <= 0:
        return None
    return max(1, round(elapsed / (done - 1) * (total - done)))


def get_marking_progress_repo() -> MarkingProgressRepository:
    """FastAPI dependency: the progress repository on the app's database."""
    return MarkingProgressRepository(get_sessionmaker(get_settings()))


class ProgressRecorder:
    """Mirror one run's bus events onto its ``marking_progress`` row.

    Subscribes to the run's own scope, so another run's events never reach it. Runs on
    its own daemon thread; :meth:`stop` drains whatever is still queued before returning,
    so the last ``MARKING_PROGRESS`` of a run is never lost. Every write carries the
    run's ``attempt``, so a recorder from an older run cannot write into a newer one.
    A write failure is logged and swallowed: progress is a display, and must never
    fail the marking it describes.
    """

    def __init__(
        self,
        repo: MarkingProgressRepository,
        paper_id: uuid.UUID,
        *,
        scope: str,
        attempt: int | None = None,
        poll_seconds: float = 0.2,
        stop_timeout_seconds: float = 5.0,
    ) -> None:
        self._repo = repo
        self._paper_id = paper_id
        self._attempt = attempt
        self._poll = poll_seconds
        self._stop_timeout = stop_timeout_seconds
        self._stage: str | None = None
        self._queue: queue.SimpleQueue[Event | None] = bus.subscribe_queue(scope)
        self._stop = threading.Event()
        self._stop_lock = threading.Lock()
        self._stopped = False
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name=f"lemely-progress-{paper_id}"
        )

    def start(self) -> ProgressRecorder:
        self._thread.start()
        return self

    def stop(self) -> None:
        """Apply what is still queued, then unsubscribe. Safe to call more than once.

        The run calls this on its failure path (before it writes the stopped tile, so a
        queued ``MARKING_PROGRESS`` cannot land after it) and again in ``finally``.
        """
        with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=self._stop_timeout)
            if self._thread.is_alive():
                # A write is stuck: the thread is still applying events after this
                # returns, so the run's ``stop_current`` can race it. The repository
                # leaves a stopped tile alone, and once the run has stored its failure
                # (``set_error``) ignores stage and tile writes altogether, which is
                # what makes that safe.
                log.warning(
                    "marking_progress_recorder_stop_timed_out",
                    paper_id=str(self._paper_id),
                    timeout_seconds=self._stop_timeout,
                )
        else:
            self._drain()
        bus.unsubscribe_queue(self._queue)

    def _drain(self) -> None:
        while True:
            try:
                event = self._queue.get_nowait()
            except queue.Empty:
                return
            if event is not None:
                self._safe_apply(event)

    def _loop(self) -> None:
        while True:
            try:
                event = self._queue.get(timeout=self._poll)
            except queue.Empty:
                if self._stop.is_set():
                    return
                continue
            if event is not None:
                self._safe_apply(event)

    def _safe_apply(self, event: Event) -> None:
        try:
            self.apply(event)
        except Exception:
            log.exception("marking_progress_write_failed", paper_id=str(self._paper_id))

    def _set_stage(self, stage: str) -> None:
        if stage != self._stage:
            self._repo.set_stage(self._paper_id, stage, attempt=self._attempt)
            self._stage = stage

    def apply(self, event: Event) -> None:
        """Apply one event. Public so tests can drive it without a thread."""
        if event.type is EventType.EXTRACTION_QUEUED:
            self._set_stage("queued")
        elif event.type in (EventType.EXTRACTION_DEQUEUED, EventType.EXTRACTION_PROGRESS):
            self._set_stage("extract")
        elif event.type is EventType.MARKING_PROGRESS:
            if event.payload.get("phase") == "complete":
                self._set_stage("done")
                return
            question_id = event.payload.get("question_id")
            if isinstance(question_id, str) and question_id:
                self._repo.mark_question(
                    self._paper_id, question_id, blank=None, attempt=self._attempt
                )
                self._stage = "mark"
