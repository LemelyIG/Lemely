"""Marking progress: ETA and the recorder that mirrors a run onto its row (redesign L6)."""

from __future__ import annotations

import json
import queue
import re
import threading
import time
from typing import TYPE_CHECKING, Literal, cast

import anyio
import structlog
from pydantic import TypeAdapter, ValidationError

from lemely.db.catalogue_repo import PAPER_REFUSAL_MESSAGES
from lemely.db.marking_progress_repo import MarkingProgressRepository
from lemely.db.models.enums import UploadStatus
from lemely.db.session import get_sessionmaker
from lemely.io.scan_limits import looks_like_pdf
from lemely.runtime import sandbox
from lemely.runtime.events import Event, EventType, bus
from lemely.web.deps import get_settings
from lemely.web.schemas_marking import (
    MAX_PAGES,
    MarkingProgressDTO,
    PageCropDTO,
    RecentUploadDTO,
    TileQuestionDTO,
    UploadResultsDTO,
)
from lemely.web.sse import SSE_DONE_FRAME

if TYPE_CHECKING:
    import uuid
    from collections.abc import AsyncIterator, Awaitable, Callable
    from datetime import datetime

    from lemely.core.schemas import ExamMetadata
    from lemely.db.marking_progress_repo import ProgressSnapshot
    from lemely.db.teacher_paper_repo import TeacherPaperRow
    from lemely.web.schemas_marking import PaperFoundDTO, StageLiteral

log = structlog.get_logger(__name__)

RunStatus = Literal["pending", "processing", "complete", "failed"]

_CROPS = TypeAdapter(list[PageCropDTO])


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


def _blank_flag(event: Event) -> bool | None:
    """Whether the question this frame reports was a written answer left blank.

    The frame's ``marker_source`` is the one signal for it: ``correct_paper`` gives a written
    leaf nothing was written for ``"blank"`` (no model call, an unflagged zero), and nothing
    else. An unanswered MCQ is ``"deterministic"`` and stays in review, because an unread
    bubble can look empty (owner decision 53), so it is not blank here. A frame that names no
    source says nothing, so the flag stays unknown (``None``).
    """
    source = event.payload.get("marker_source")
    return source == "blank" if isinstance(source, str) else None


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
                    self._paper_id, question_id, blank=_blank_flag(event), attempt=self._attempt
                )
                self._stage = "mark"


def build_progress_dto(
    *,
    paper_id: str,
    status: RunStatus,
    lost: bool,
    snapshot: ProgressSnapshot | None,
    fallback_stage: str | None,
    counter: tuple[int, int] | None,
    paper: PaperFoundDTO | None,
    error: str | None,
    now: datetime,
) -> MarkingProgressDTO:
    """Assemble the progress DTO from the persisted row, or a teacher row's counter.

    A student run has a snapshot with per-question tiles. A teacher run has only the
    row's ``stage`` and ``(index, total)`` counter, so its board stays empty and the
    counts come from the counter. Nothing here is estimated except the ETA.

    ``error`` is passed in already fit for a browser: the snapshot's stored failure text
    is never read here.
    """
    questions = list(snapshot.questions) if snapshot else []
    if questions:
        done, total = sum(1 for q in questions if q.state == "done"), len(questions)
    elif counter is not None:
        done, total = counter
    else:
        done, total = 0, None
    stage = snapshot.stage if snapshot and snapshot.stage else fallback_stage
    eta = (
        estimate_eta_seconds(
            done=done, total=total, mark_started_at=snapshot.mark_started_at, now=now
        )
        if snapshot and status == "processing" and not lost
        else None
    )
    return MarkingProgressDTO(
        paperId=paper_id,
        status=status,
        stage=cast("StageLiteral | None", stage),
        lost=lost,
        questions=[TileQuestionDTO(id=q.id, state=q.state, blank=q.blank) for q in questions],
        done=done,
        total=total,
        etaSeconds=eta,
        paper=paper,
        error=error,
        missingPages=list(snapshot.missing_pages) if snapshot else [],
    )


async def progress_event_stream(
    load: Callable[[], MarkingProgressDTO],
    *,
    poll_seconds: float = 1.0,
    heartbeat_seconds: float = 15.0,
    max_seconds: float = 240.0,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
) -> AsyncIterator[str]:
    """Poll the persisted progress and stream changes as SSE (works on any instance).

    Sends a frame only when the DTO changed, ``: ping`` after ``heartbeat_seconds``
    without a frame (Cloudflare closes a response silent for 100 s), and closes itself
    with a ``reconnect`` frame after ``max_seconds`` (Cloud Run cuts a request at
    300 s). The heartbeat deadline runs from the last frame sent to the browser, as in
    :func:`lemely.web.sse.bus_event_stream`. Ends with ``[DONE]`` on a terminal or lost
    run. A failed load (the paper was deleted, the database blipped) ends the stream
    with ``reconnect`` and ``[DONE]``: the client's next request gets the real answer.
    """
    started = last_write = clock()
    last_body: str | None = None
    while True:
        try:
            dto = await anyio.to_thread.run_sync(load)
        except Exception:
            log.exception("marking_progress_stream_load_failed")
            yield f"data: {json.dumps({'type': 'reconnect'})}\n\n"
            yield SSE_DONE_FRAME
            return
        body = dto.model_dump_json()
        if body != last_body:
            yield f'data: {{"type": "progress", "progress": {body}}}\n\n'
            last_body, last_write = body, clock()
        if dto.status in ("complete", "failed") or dto.lost or dto.stage == "refused":
            yield SSE_DONE_FRAME
            return
        now = clock()
        if now - started >= max_seconds:
            yield f"data: {json.dumps({'type': 'reconnect'})}\n\n"
            yield SSE_DONE_FRAME
            return
        if now - last_write >= heartbeat_seconds:
            yield ": ping\n\n"
            last_write = clock()
        if is_disconnected is not None and await is_disconnected():
            return
        await sleep(poll_seconds)


def parse_page_crops(raw: str | None) -> list[PageCropDTO]:
    """Parse the ``crops`` multipart field. Empty means "no crops saved"."""
    if raw is None or raw.strip() == "":
        return []
    try:
        crops = _CROPS.validate_json(raw)
    except ValidationError as exc:
        raise ValueError(f"Malformed crops: {exc.errors()[0]['msg']}") from exc
    if len(crops) > MAX_PAGES:
        raise ValueError(f"Too many crops: at most {MAX_PAGES} pages")
    if len({crop.page for crop in crops}) != len(crops):
        raise ValueError("Malformed crops: pages must be unique")
    return crops


#: The child-side function that turns an image scan into the downloaded PDF.
SCAN_PDF_TARGET = "lemely.io.scan_render.image_scan_as_pdf"

#: The one sentence a scan the PDF download refuses shows a browser.
SCAN_NOT_CONVERTIBLE_MESSAGE = "The stored scan is not a readable image or PDF"

#: A subject code a ``Content-Disposition`` filename may carry: four ASCII digits.
#: The metadata validators accept any Unicode decimal digit, which the Latin-1
#: header cannot encode.
_ASCII_SUBJECT_CODE = re.compile(r"[0-9]{4}")


def scan_bytes_as_pdf(data: bytes, content_type: str | None, max_bytes: int) -> bytes:
    """The stored scan as a PDF: a stored PDF byte for byte, an image converted page-for-page.

    A PDF is recognised by its bytes: the magic at the start, or, for a scan accepted as a
    PDF, within the first kilobyte (readers tolerate leading junk there). The declared type
    alone never decides: a PNG sent as ``application/pdf`` is an image and is converted, or
    the download would be a PNG named ``.pdf``. A PDF is returned unchanged. An image is
    converted in :data:`~lemely.runtime.sandbox.INTERACTIVE_WORKER` (memory-limited, killed past
    ``preview_timeout_seconds``) by :func:`~lemely.io.scan_render.image_scan_as_pdf`,
    whose PDF is at most ``max_bytes``. Its refusals arrive as
    :class:`~lemely.io.scan_limits.ScanRejectedError`; a worker failure as
    :class:`~lemely.runtime.sandbox.SandboxFailure`. The caller maps both.
    """
    # Accepted scan images may contain PDF markers in metadata or trailing bytes.
    image_signature = data.startswith(
        (
            b"\x89PNG\r\n\x1a\n",
            b"\xff\xd8\xff",
            b"II*\x00",
            b"MM\x00*",
            b"II+\x00",
            b"MM\x00+",
            b"BM",
        )
    ) or (data.startswith(b"RIFF") and data[8:12] == b"WEBP")
    if looks_like_pdf(data) or (
        not image_signature and content_type == "application/pdf" and b"%PDF-" in data[:1024]
    ):
        return data
    return sandbox.INTERACTIVE_WORKER.call(
        SCAN_PDF_TARGET,
        data,
        max_bytes,
        timeout=sandbox.sandbox_settings().preview_timeout_seconds,
        result_type=bytes,
    )


def pdf_filename(metadata: ExamMetadata | None) -> str:
    """``0580-42-scan.pdf`` for paper 4 variant 2 of 0580; ``scan.pdf`` until the paper is known.

    Also ``scan.pdf`` for a subject code that is not four ASCII digits: the name
    goes into a Latin-1 header, and the stored metadata stays as it was accepted.
    """
    if metadata is None or not _ASCII_SUBJECT_CODE.fullmatch(metadata.subject_code):
        return "scan.pdf"
    return f"{metadata.subject_code}-{metadata.paper_number}{metadata.paper_variant}-scan.pdf"


def upload_results_link(
    row: TeacherPaperRow,
    taught_classes: set[uuid.UUID],
    *,
    released: bool = True,
    taught_students: set[uuid.UUID] | None = None,
) -> UploadResultsDTO | None:
    """The results target of a marked upload, or ``None``.

    The caller passes the classes the viewer runs and only for the viewer's own upload: a link
    to a class they do not teach would 404 on the results page, so it is never offered.

    A paper in a bulk-upload batch links to its student's attempt only once the batch is
    released, the attempt exists, and the student is still in one of the viewer's classes
    (``taught_students``); the student's page would be a 404 otherwise.
    """
    if row.status is not UploadStatus.complete:
        return None
    if row.result_class_id is not None and row.result_exam_key is not None:
        if row.result_class_id not in taught_classes:
            return None
        return UploadResultsDTO(
            kind="class_exam",
            classId=str(row.result_class_id),
            examKey=row.result_exam_key,
            studentId=None,
            attemptId=None,
        )
    if row.student_id is not None and row.result_attempt_id is not None:
        if row.batch_id is not None and (
            not released or row.student_id not in (taught_students or set())
        ):
            return None
        return UploadResultsDTO(
            kind="student_paper",
            classId=None,
            examKey=None,
            studentId=str(row.student_id),
            attemptId=str(row.result_attempt_id),
        )
    return None


def recent_upload_dto(
    row: TeacherPaperRow,
    open_review_items: int,
    uploader_name: str | None = None,
    results: UploadResultsDTO | None = None,
) -> RecentUploadDTO:
    """One teacher upload as a recent-uploads row. ``namesNeedYou`` is L12's to fill.

    ``open_review_items`` is the paper's open review-queue count (see
    ``TeacherPaperRepository.open_review_counts``). It becomes ``toReview`` only for a
    finished paper: a run in flight has queued nothing yet.
    """
    # Lazy: the router imports this module, so a top-level import would be a cycle.
    from lemely.web.routers.teacher import _QUEUED_STAGE, NO_SCHEME_MESSAGE

    metadata = row.metadata or (row.report.correction.metadata if row.report else None)
    code = (
        f"{metadata.subject_code}/{metadata.paper_number}{metadata.paper_variant}"
        if metadata
        else None
    )
    done: int | None = None
    total: int | None = None
    to_review: int | None = None
    if row.status is UploadStatus.complete:
        # Same as the progress route, which reports any complete row as done.
        kind = "marked"
        to_review = open_review_items
    elif row.stale or row.status is UploadStatus.failed:
        kind = (
            "no_scheme"
            if row.error == NO_SCHEME_MESSAGE
            else "refused"
            if row.error in PAPER_REFUSAL_MESSAGES
            else "stopped"
        )
    elif row.status is UploadStatus.processing and row.stage != _QUEUED_STAGE:
        kind = "marking"
        if row.progress is not None:
            done, total = row.progress
    else:
        kind = "queued"
    return RecentUploadDTO(
        paperId=str(row.id),
        title=row.original_filename or "Scan",
        code=code,
        uploadedAt=row.created_at,
        papers=1,
        kind=kind,
        done=done,
        total=total,
        toReview=to_review,
        namesNeedYou=None,
        uploaderName=uploader_name,
        results=results,
    )
