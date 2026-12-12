"""Teacher portal (grading console) endpoints.

Owned by the teacher-portal worker; extends the app factory's mounted router in
place (``app.py`` is never edited). Every endpoint computes its payload from real
core logic — the extraction/grading pipeline in :mod:`lemely.web.services.grading`,
the :class:`HistoryStore`, the analytics helpers, parsed mark schemes, and the
deterministic scheme parser. Screen fields with no backend source (attendance,
retention minutes, hand-written narratives) are returned empty / omitted; see
:mod:`lemely.web.schemas_teacher` for the per-field provenance docs.

Papers uploaded through the console are an object in
:class:`~lemely.io.storage.StorageBackend` plus a row in ``teacher_papers``
(:class:`~lemely.db.teacher_paper_repo.TeacherPaperRepository`, spec §4.2):
no state lives in this process, so any Cloud Run instance can answer a polled
route and a restart loses nothing mid-run.
"""

# FastAPI ``Depends``/``response_model`` and pydantic model construction need these
# type imports at runtime; TC00x would move them into ``TYPE_CHECKING`` and break
# dependency injection. (The per-file-ignore in pyproject.toml handles this.)
from __future__ import annotations

import functools
import hashlib
import math
import queue
import tempfile
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Literal, NoReturn, Protocol

import anyio
import structlog
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)

from lemely.core.analytics import (
    aggregate_weaknesses_from_history,
    compare_performance,
)
from lemely.core.at_risk import (
    AtRiskFlag,
    AtRiskReason,
    BelowTargetEvidence,
    DecliningTrendEvidence,
    InactivityEvidence,
    assess_at_risk,
    flag_fingerprint,
)
from lemely.core.deletion import RETENTION_DAYS
from lemely.core.generation import GeneratedQuestion, GeneratedQuiz
from lemely.core.history import (
    GRADE_ORDER,
    HistoryStoreProtocol,
    PaperRecord,
    StudentHistory,
    grade_bearing,
    is_grade_bearing,
    is_paper,
    latest_grade_bearing,
)
from lemely.core.metered_actions import MAX_ESTIMATE_INPUTS, MeteredAction, UsageTarget
from lemely.core.object_keys import SCHEME_OBJECT_NAME
from lemely.core.payer_chain import UsageBlockReason
from lemely.core.rounding import round_half_up
from lemely.core.schemas import (
    REVIEW_CONFIDENCE_THRESHOLD,
    AccuracyReport,
    ExamMetadata,
    WeaknessReport,
    marker_scored,
)
from lemely.core.team_permissions import TeamPermission
from lemely.db.at_risk_repo import (
    AtRiskAcknowledgementRow,
    AtRiskAckOwnershipError,
    AtRiskAckService,
)
from lemely.db.catalogue_repo import (
    INACTIVE_SUBJECT_MESSAGE,
    CatalogueService,
    PaperRefusedError,
)
from lemely.db.class_repo import ClassService, RosterEntry
from lemely.db.deletion_repo import (
    DeletedTeacherPaper,
    PaperDeletionError,
    PaperNotFoundError,
    PaperNotRestorableError,
    TeacherPaperDeletionService,
)
from lemely.db.exam_cells_repo import ExamCellsRepository
from lemely.db.history_repo import parse_user_id
from lemely.db.models.enums import SESSION_MONTH_LABELS, QuestionSource, Role, UploadStatus
from lemely.db.question_bank_repo import (
    QuestionBankRow,
    QuestionBankService,
    generated_questions_to_bank_rows,
)
from lemely.db.released_attempt import SYNC_FAILED, ReleasedAttemptSyncError
from lemely.db.scheme_corpus_repo import SchemeCorpusRepository, SchemeCorpusRow
from lemely.db.teacher_paper_repo import (
    BatchStudentTakenError,
    ResultsLinkError,
    RosterStudent,
    StudentNotInClassesError,
    TeacherPaperDeletedError,
    TeacherPaperRepository,
    TeacherPaperRow,
    TeacherRunSupersededError,
)
from lemely.db.upload_batch_repo import (
    BatchNotFoundError,
    BatchReleasedError,
    BatchRow,
    NothingToReleaseError,
    UploadBatchRepository,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
from lemely.db.review_queue_rules import review_reasons_for
from lemely.db.review_repo import ReviewService, visible_rosters
from lemely.db.student_profile_repo import StudentProfileService
from lemely.io.det.profiles import get_profile
from lemely.io.gemini import GeminiClient, script_cost_scope
from lemely.io.grade_boundaries import GradeBoundaryStore
from lemely.io.question_generation import QuestionGenerator
from lemely.io.scan_limits import ScanRejectedError
from lemely.io.scan_metadata import ScanMetadataExtractor
from lemely.io.scan_render import RenderRefused
from lemely.io.scheme_parse import SCHEME_READ_FAILED_MESSAGE, parse_scheme_in_worker
from lemely.io.storage import StorageBackend, StorageObjectNotFoundError
from lemely.io.teacher_quiz import TeacherQuizBuilder
from lemely.runtime import sandbox
from lemely.runtime.config import Settings, llm_key_configured
from lemely.runtime.errors import ExternalServiceError
from lemely.runtime.events import Event, EventType, bus, current_run_id
from lemely.web.deps import (
    AuthContext,
    TeamActor,
    get_at_risk_ack_service,
    get_auth_context,
    get_boundary_store,
    get_catalogue_service,
    get_class_service,
    get_exam_cells_repo,
    get_gemini_client,
    get_history_store,
    get_question_bank_service,
    get_review_service,
    get_scheme_corpus_repo,
    get_settings,
    get_storage_backend,
    get_student_profile_service,
    get_teacher_paper_deletion_service,
    get_teacher_paper_repo,
    get_upload_batch_repo,
    require_role,
    require_team_permission,
)
from lemely.web.schemas import (
    question_to_dto,
    weak_area_to_dto,
)
from lemely.web.schemas_analytics import (
    AtRiskListDTO,
    AtRiskListEntryDTO,
    AttemptDTO,
    StudentDetailDTO,
    StudentEngagementDTO,
    StudentTrendPointDTO,
    StudentWeaknessDTO,
    SubjectPredictionDTO,
)
from lemely.web.schemas_marking import (
    BatchCreatedDTO,
    BatchDTO,
    BatchPaperDTO,
    LinkDTO,
    SetStudentBody,
    StudentOptionsDTO,
)
from lemely.web.schemas_teacher import (
    AcknowledgeAtRiskRequestDTO,
    AtRiskAcknowledgementDTO,
    AtRiskFlagDTO,
    AtRiskStudentDTO,
    BatchTabDTO,
    DeletedTeacherPaperDTO,
    DeletedTeacherPapersDTO,
    DetectedFieldDTO,
    GradingQueueDTO,
    OverviewDTO,
    PaperDetailDTO,
    PaperKind,
    PaperLifecycle,
    PaperLinkDTO,
    PaperListDTO,
    PaperProgressDTO,
    PaperSummaryDTO,
    PipelineStepDTO,
    PreviewQuestionDTO,
    QuestionPoolDTO,
    QueueRowDTO,
    QuizPoolsDTO,
    QuizPreviewDTO,
    QuizTopicDTO,
    QuizTopicsDTO,
    RecentActivityDTO,
    SchemeListDTO,
    SchemeRowDTO,
    StatCardDTO,
    StudentRowDTO,
    UploadResponseDTO,
)
from lemely.web.services.cover_link import (
    batch_class_results,
    fail_cover_read,
    read_and_match,
    record_unread,
)
from lemely.web.services.marking_progress import parse_page_crops
from lemely.web.services.upload_batches import (
    batch_dto,
    batch_paper_dto,
    effective_link,
    ready_to_release,
    student_options,
)
from lemely.web.upload_utils import (
    IDEMPOTENCY_KEY_RE,
    SANDBOX_FAILED_DETAIL,
    SCHEME_PARSE_UNAVAILABLE_DETAIL,
    check_scan_geometry,
    check_upload_cap,
    safe_upload_name,
    sandbox_failure_to_http,
    scan_object_name,
)
from lemely.web.usage import (
    USAGE_UNAVAILABLE_MESSAGE,
    MeteredJob,
    UsageBlocked,
    UsageGrantContext,
    UsageMeter,
    UsageUnavailable,
    get_usage_meter,
    request_from_team,
    require_usage,
)

log = structlog.get_logger(__name__)

# Every teacher-portal route is staff-only. Gating at the router level means a
# 401 (no/invalid token) or 403 (student/parent) is enforced uniformly and any
# future teacher route inherits the guard by construction. Per-teacher row-level
# tenancy (a teacher only seeing their own classes) landed in P3.1: the class
# CRUD/roster/enrolment routes live in ``lemely.web.routers.classes`` on top of
# the DB-backed class model (D3.1), not the shared interim HistoryStore.
router = APIRouter(
    prefix="/api",
    dependencies=[Depends(require_role(Role.teacher, Role.school_admin, Role.platform_admin))],
)

# Hard cap on a single uploaded file (scan or mark scheme). Uploads are streamed
# to disk in chunks and aborted with a 413 once this many bytes are seen, so a
# hostile client cannot exhaust disk by streaming an unbounded body.
_MAX_UPLOAD_BYTES = 25 * 1024 * 1024
_UPLOAD_CHUNK_BYTES = 1024 * 1024

#: The preview's render, run in :data:`~lemely.runtime.sandbox.INTERACTIVE_WORKER`
#: (#260). Named by dotted path: the worker imports it in its child.
PREVIEW_TARGET = "lemely.io.scan_render.render_preview_png"

#: How the preview is drawn, as far as a cached thumbnail is concerned. Part
#: of :func:`preview_etag`: bump it whenever a change to
#: :func:`~lemely.io.scan_render.render_preview_png` changes the pixels it
#: draws (size, DPI, colour), so every browser's cached thumbnail stops
#: matching and is drawn again. 2: image scans are drawn by Pillow, as the
#: marker reads them, not by MuPDF (final review R3, I1).
PREVIEW_RENDER_VERSION = 2

#: The preview's caching (owner decision S2, #249): the browser may keep the
#: thumbnail but must revalidate on every view, and the revalidation runs the
#: route's full authorisation check before any ``304``.
_PREVIEW_CACHE_CONTROL = "private, no-cache"


def preview_etag(row: TeacherPaperRow) -> str:
    """The ETag of a paper's preview: its id, its stored object and the render version.

    ``storage_path`` names the stored object, and it is immutable per paper:
    :meth:`TeacherPaperRepository.create` is the only writer of the column,
    the upload key carries the paper's own server-generated uuid, and storage
    is create-only, so the bytes under it never change while the row exists.
    The digest is truncated to 128 bits, plenty to tell one thumbnail from
    another; it is not a secret and grants nothing (the route checks
    visibility before it compares one).
    """
    material = f"{row.id}:{row.storage_path}:{PREVIEW_RENDER_VERSION}".encode()
    return '"' + hashlib.sha256(material).hexdigest()[:32] + '"'


def _opaque_tag(entity_tag: str) -> str | None:
    """The quoted opaque tag of one RFC 9110 entity-tag, ``W/`` dropped; ``None`` if malformed."""
    tag = entity_tag.removeprefix("W/")
    if len(tag) < 2 or not tag.startswith('"') or not tag.endswith('"') or '"' in tag[1:-1]:
        return None
    return tag


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    """Whether an ``If-None-Match`` value matches ``etag`` (RFC 9110 section 13.1.2).

    ``*`` matches any current representation; otherwise the value is a
    comma-separated list of entity-tags, compared with the weak comparison
    the header calls for: a ``W/`` prefix on either side is ignored and the
    quoted opaque tags must be equal byte for byte. A malformed member (an
    unquoted tag, a lower-case ``w/``) matches nothing, and no header
    matches nothing. A comma inside a quoted tag is not supported: the tags
    this route issues are hex digits.
    """
    if if_none_match is None:
        return False
    if if_none_match.strip() == "*":
        return True
    ours = _opaque_tag(etag)
    if ours is None:
        return False
    return any(_opaque_tag(member.strip()) == ours for member in if_none_match.split(","))


# Confidence at/above which a marked question is treated as auto-graded; below it
# the question is surfaced in the teacher review queue. Aliases the single domain
# definition in ``lemely.core.schemas`` (D2.2) — never re-literalise this value.
_REVIEW_CONFIDENCE = REVIEW_CONFIDENCE_THRESHOLD

# The grade ladder, best to worst. Aliases the single domain definition in
# ``lemely.core.at_risk`` (D3.3) — never re-literalise this value.
_GRADE_ORDER = GRADE_ORDER

# Grades that make the roster's ``gradeAtRisk`` badge / the overview's "At risk"
# stat card light up. This is a *different, shallower* signal than the D3.3
# at-risk *flag* engine below (``assess_at_risk``/``_at_risk``): it just means
# "this grade is low right now", not "this student is on a declining
# trajectory" — the two must not be conflated. Kept as its own literal set
# because it has no analogue in ``lemely.core.at_risk``.
_AT_RISK_GRADES = {"D", "E", "F", "G", "U"}

# The staff triple every route needing per-caller tenancy scoping (overview,
# student detail, at-risk list, P3.3) authenticates against. Named so the long
# Annotated[...] signatures stay under the line-length limit, mirroring
# ``lemely.web.routers.classes._STAFF_ROLES`` exactly (same three roles, same
# reasoning) — not re-imported from there to avoid a classes<->teacher import
# cycle (``classes.py`` already imports from this module).
_STAFF_ROLES = (Role.teacher, Role.school_admin, Role.platform_admin)

# Paymob billing Phase 03 (spec §2.3): routes an assistant may use for their lead
# teacher. All pass the router's STAFF triple, so the wired role guard is unchanged.
_TEAM_VIEW = require_team_permission(TeamPermission.VIEW_RESULTS, *_STAFF_ROLES)
_TEAM_MARK = require_team_permission(TeamPermission.MARK, *_STAFF_ROLES)
_TEAM_REGRADE = require_team_permission(TeamPermission.REGRADE, *_STAFF_ROLES)
_TEAM_QUIZ = require_team_permission(TeamPermission.GENERATE_QUIZ, *_STAFF_ROLES)
_TEAM_MANAGE_CLASSES = require_team_permission(TeamPermission.MANAGE_CLASSES, *_STAFF_ROLES)
_TEAM_MANAGE_STUDENTS = require_team_permission(TeamPermission.MANAGE_STUDENTS, *_STAFF_ROLES)

#: Per-band ceiling on how many previously generated bank questions
#: :func:`_existing_questions` pulls in as reuse material. A bound, not a
#: page size: the builder only ever needs a few candidates per band, and an
#: unbounded read would grow with a teacher's whole generation history.
_REUSE_POOL_PER_BAND = 20


# ---------------------------------------------------------------------------
# Papers: background grading against the repository and the storage seam.
# ---------------------------------------------------------------------------

#: The phases :func:`_run_grading_job` walks, in the order it walks them, paired
#: with the console's label for each. ``TeacherPaperRow.stage`` holds one of
#: these ids, or :data:`_QUEUED_STAGE` while the extraction waits for the
#: marking-run slot; :func:`_live_pipeline_steps` turns it into the Pipeline
#: panel's rows. Ingestion is not here because it is finished before the job starts.
_JOB_STAGES: tuple[tuple[str, str], ...] = (
    ("detect", "Exam details read"),
    ("scheme", "Mark scheme parsed"),
    ("extract", "Handwriting read"),
    ("mark", "Questions marked"),
)

#: What the client is told when ``POST /api/schemes`` parsed a scheme but could
#: not store its PDF (the cause goes to the ``scheme_pdf_store_failed`` log line).
_SCHEME_STORE_FAILED_DETAIL = "Storing the mark scheme PDF failed. Try again in a moment."

#: The row's ``stage`` while its extraction waits for this process's one
#: marking-run slot (:func:`~lemely.io.run_cap.marking_run_slot`, #260, #271):
#: a student's run, or another job, holds the scan's pages. Not a phase of its
#: own: :func:`_live_pipeline_steps` shows it as the extract step, still
#: active, with :data:`_QUEUED_COUNT` where its counter would be.
_QUEUED_STAGE = "queued"

#: What the extract step says, in its counter's place, while the run waits.
_QUEUED_COUNT = "Waiting for another paper"

# One worker so Queued means queued — a paper genuinely waiting behind another
# on this instance (DS13). Raising it is a one-line change now that per-run
# event scoping (spec §4.5) is in place: `_run_grading_job` sets
# `current_run_id` itself at the top of its own call, so two jobs on two pool
# threads scope correctly regardless of worker count. The trap for whoever
# raises this is a level down, not here: if raising it also means splitting
# one paper's own work across threads (a `ThreadPoolExecutor` or `Thread`
# added inside `lemely/io/gemini.py`, `io/correction_ai.py` or
# `io/answer_extraction.py`, none of which exist today), every submitted piece
# of work must run under `contextvars.copy_context()` — a bare `.submit()`
# does not propagate `current_run_id` into its worker thread, and an event
# published without it carries no run id, which `EventBus.publish` then
# delivers to *every* concurrent run's queue (see `lemely/web/sse.py`'s module
# docstring).
_grading_pool: ThreadPoolExecutor = ThreadPoolExecutor(
    max_workers=1, thread_name_prefix="lemely-grading"
)

#: How long :func:`_track_progress` blocks on its queue before re-checking its
#: stop flag. Bounds tracker shutdown latency; it is not a progress-poll rate,
#: since a queued event wakes the ``get`` immediately.
_TRACKER_POLL_SECONDS = 0.2

#: Shown (with a retry re-enabled) for a ``processing`` row whose ``updated_at``
#: has not moved in ``stale_after`` — the worker that owned it died (a crash, a
#: deploy) without a chance to call :meth:`~TeacherPaperRepository.fail`.
_LOST_RUN_ERROR = "This run was lost when its server instance stopped. Re-run marking to try again."

#: Shown when a paper's usage hold expired while it waited in the queue and the
#: balance no longer covers it (``job.run()`` raises :class:`UsageBlocked` on entry).
CREDITS_RAN_OUT_MESSAGE = (
    "Credits ran out while this paper was waiting. Top up, then re-run marking."
)

#: The sentence a queued paper fails with when it is blocked on entry, by reason and by
#: whether the run is an assistant's. An assistant's work is billed to the lead (R4), so
#: where only the lead can act (credits, plan, debt) the assistant is pointed at them.
_USAGE_BLOCKED_MESSAGES: dict[tuple[UsageBlockReason, bool], str] = {
    (UsageBlockReason.INSUFFICIENT_CREDITS, False): CREDITS_RAN_OUT_MESSAGE,
    (UsageBlockReason.INSUFFICIENT_CREDITS, True): (
        "Credits ran out while this paper was waiting. Ask the lead teacher to top up "
        "or raise your limit, then re-run marking."
    ),
    (UsageBlockReason.USAGE_LIMIT_REACHED, False): (
        "A usage limit was reached while this paper was waiting, so it was not marked. "
        "Re-run marking once the limit allows."
    ),
    (UsageBlockReason.USAGE_LIMIT_REACHED, True): (
        "Your usage limit was reached while this paper was waiting, so it was not marked. "
        "Ask the lead teacher to raise it, then re-run marking."
    ),
    (UsageBlockReason.NO_ACTIVE_PLAN, False): (
        "There is no active plan or credit to mark this paper, so it was not marked. "
        "Add credits, then re-run marking."
    ),
    (UsageBlockReason.NO_ACTIVE_PLAN, True): (
        "The lead teacher has no active plan or credit to mark this paper, so it was not "
        "marked. Ask them to add credits, then re-run marking."
    ),
    (UsageBlockReason.OUTSTANDING_DEBT, False): (
        "An unpaid balance is blocking marking, so this paper was not marked. "
        "Settle it, then re-run marking."
    ),
    (UsageBlockReason.OUTSTANDING_DEBT, True): (
        "An unpaid balance on the lead teacher's account is blocking marking, so this "
        "paper was not marked. Ask them to settle it, then re-run marking."
    ),
    (UsageBlockReason.OUT_OF_SEAT_SCOPE, False): (
        "This paper is not covered by your plan, so it was not marked."
    ),
    (UsageBlockReason.OUT_OF_SEAT_SCOPE, True): (
        "This paper is not covered by the lead teacher's plan, so it was not marked."
    ),
}


def usage_blocked_message(reason: UsageBlockReason, *, assistant: bool) -> str:
    """The sentence a paper blocked on entry fails with ("credits ran out" only for credits).

    ``assistant`` is whether the run bills a lead teacher on an assistant's behalf: the
    sentence then names the lead wherever only the lead can act.
    """
    return _USAGE_BLOCKED_MESSAGES[(reason, assistant)]


def _viewer(auth: AuthContext) -> tuple[uuid.UUID, Role]:
    """The caller's id and platform role, parsed off the validated token."""
    return parse_user_id(auth.user_id), Role(auth.role)


def _require_paper(
    repo: TeacherPaperRepository, auth: AuthContext, paper_id: str
) -> TeacherPaperRow:
    """The visible paper or a 404 — unknown and not-visible are indistinguishable.

    Routed through :meth:`TeacherPaperRepository.get_visible` (DS11), never
    :meth:`~TeacherPaperRepository.get` — the latter has no visibility filter
    at all and exists only for the background worker acting on a run it
    already claimed, not for a request made by a person.
    """
    try:
        target = uuid.UUID(paper_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"Unknown paper: {paper_id}") from None
    viewer_id, viewer_role = _viewer(auth)
    row = repo.get_visible(target, viewer_id=viewer_id, viewer_role=viewer_role)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Unknown paper: {paper_id}")
    return row


def _download_to(storage: StorageBackend, bucket: str, key: str, dest: Path) -> Path:
    """Materialise one object as a file for the pipeline; the caller owns ``dest``'s directory.

    Runs on the grading pool's own thread, never the event loop, so — unlike
    the upload routes' ``storage.upload`` calls — this blocking read needs no
    ``anyio.to_thread`` wrapping.
    """
    dest.write_bytes(storage.download(bucket, key))
    return dest


def _row_kind(row: TeacherPaperRow) -> PaperKind:
    """Classify a paper row for the console: ``graded``/``review`` only once complete.

    A ``report_json`` left over from a prior run does not, by itself, make a
    row ``graded`` — ``claim_run`` does not clear it, so a paper being
    regraded keeps its old report while ``status`` moves to ``processing``.
    Requiring ``status is complete`` alongside the report is what keeps a
    regrade in flight from reading as already finished.
    """
    if row.report is not None and row.status is UploadStatus.complete:
        return _paper_kind(row.report)
    if row.stale or row.status is UploadStatus.failed:
        return "failed"
    return "processing" if row.status is UploadStatus.processing else "queued"


def _row_error(row: TeacherPaperRow) -> str | None:
    """The reason to show for a row, substituting the lost-run copy when stale."""
    return _LOST_RUN_ERROR if row.stale else row.error


def _paper_label(row: TeacherPaperRow) -> str:
    """Human name for a paper card.

    ``Paper 3 V1 May/June 2020 - 2026-08-12`` once detection (or a completed
    grade) has produced metadata: what the paper *is*, plus the date it was
    uploaded so repeat attempts at the same paper stay distinguishable.

    Until then, the teacher's own filename — the one thing about this upload
    they already recognise. Never the raw id.
    """
    metadata = row.metadata or (row.report.correction.metadata if row.report else None)
    if metadata is None:
        return row.original_filename or str(row.id)
    session: str = metadata.session_month
    if metadata.session_year is not None:
        session = f"{session} {metadata.session_year}"
    return (
        f"Paper {metadata.paper_number} V{metadata.paper_variant} "
        f"{session} - {row.created_at.date().isoformat()}"
    )


def _track_progress(
    repo: TeacherPaperRepository,
    paper_id: uuid.UUID,
    q: queue.SimpleQueue[Event | None],
    stop: threading.Event,
) -> None:
    """Drain bus events onto the row so a polling client can see how far a run has got.

    The pipeline publishes ``EXTRACTION_PROGRESS`` / ``MARKING_PROGRESS`` with
    ``index``/``total`` as it walks the question list. Mirroring them onto the
    row is what lets a teacher who reloads the page mid-run still see how far
    the run has got: a client only reaches this state through polling, and a
    reloaded page has, by definition, missed everything published before it
    asked again.

    Scoped to this run by the queue itself (``q`` is
    ``bus.subscribe_queue(f"teacher:{paper_id}")`` in :func:`_run_grading_job`,
    matching the ``current_run_id`` that call sets), never by the event
    payload (spec §4.5, DS10): neither progress event type carries a
    ``paper_id`` at all — ``lemely.io.answer_extraction`` and
    ``lemely.io.correction_ai`` publish per-question progress with no run
    identity attached — so a ``payload["paper_id"] == str(paper_id)`` filter
    was never viable here and this function never tried one. Two concurrent
    runs — on this instance, or, once :data:`_grading_pool` grows past one
    worker (DS13), on two — each get their own scoped queue and so cannot mix
    counters, whatever payload shape either publisher emits.

    ``EXTRACTION_QUEUED`` (the run waits for the process's one marking-run
    slot, :mod:`lemely.io.run_cap`) moves the row to :data:`_QUEUED_STAGE`.
    The waiting run publishes it again every minute, and each write moves the
    row's ``updated_at``: a queued row is alive, and is not reported as a lost
    run after ``stale_run_after_seconds`` (900 s) however long it waits. And
    ``EXTRACTION_DEQUEUED`` (the run holds the slot, published only by a run
    that waited) moves it back to ``extract``, the stage the run was in when
    it queued. Without that event the row would leave "queued" only on the
    run's next event, which comes after the scan render (up to the extraction
    worker's timeout, 33 s at worst measured).

    Shutdown is the caller's ``stop`` flag, deliberately **not** the queue's
    ``None`` sentinel. Scoping means a foreign run's ``publish_done()`` no
    longer reaches this queue in practice — but this loop still does not lean
    on that: it treats ``None`` as a no-op rather than a stop condition, both
    because :meth:`~lemely.runtime.events.EventBus.publish_done` also still
    reaches every *unscoped* subscriber (which is what this function is
    directly exercised against in tests), and because relying on the sentinel
    at all would be exactly the coupling this task removed.

    Runs on its own daemon thread for the lifetime of one job.
    """
    while not stop.is_set():
        try:
            event = q.get(timeout=_TRACKER_POLL_SECONDS)
        except queue.Empty:
            continue
        if event is None:
            continue
        if event.type is EventType.EXTRACTION_QUEUED:
            repo.set_stage(paper_id, _QUEUED_STAGE)
            continue
        if event.type is EventType.EXTRACTION_DEQUEUED:
            repo.set_stage(paper_id, "extract")
            continue
        if event.type is EventType.EXTRACTION_PROGRESS:
            repo.set_stage(paper_id, "extract")
        elif event.type is EventType.MARKING_PROGRESS:
            repo.set_stage(paper_id, "mark")
        else:
            continue
        index = event.payload.get("index")
        total = event.payload.get("total")
        if isinstance(index, int) and isinstance(total, int) and total > 0:
            repo.set_progress(paper_id, index, total)


#: The failure text for a paper with no resolvable mark scheme. The recent-uploads row
#: and the progress route compare against it to show "No mark scheme" rather than
#: "Marking stopped", so change the wording here, never at a call site.
NO_SCHEME_MESSAGE = (
    "No mark scheme could be resolved for this paper — nothing was marked. "
    "Attach one on upload, or add it under Mark schemes and re-run."
)

#: The only failure text a crashed marking run stores on its paper, and the only text a failed
#: exam-only read puts on the bus. Fixed on purpose: the text of an exception can carry the
#: parameters of the statement that failed, and those hold the student's answers.
GRADING_FAILED_MESSAGE = "Grading failed. Please try again."
DETECTION_FAILED_MESSAGE = "Could not read this scan's exam details."


class _PaperIdentity(Protocol):
    subject_code: str
    paper_number: int
    paper_variant: int

    @property
    def session_month(self) -> str: ...

    @property
    def session_year(self) -> int | None: ...


def _identity_refusal(
    catalogue: CatalogueService,
    identity: _PaperIdentity,
    *,
    judge_window: bool,
    own_scheme: bool = False,
) -> str | None:
    """Why a stored or detected identity is refused, or ``None``.

    The window is judged only for the identity the paper was picked by (its scan, or the exam
    chosen for it): a scheme or a grade already stored for a paper exists, so it is not too new,
    and it is not the identity a person picked. A paper with the teacher's own scheme attached
    is never "too old" (owner decision 147); too new still applies.
    """
    if judge_window:
        return catalogue.marking_refusal(
            identity.subject_code,
            identity.paper_number,
            identity.session_month,
            identity.session_year,
            identity.paper_variant,
            own_scheme=own_scheme,
        )
    return catalogue.marking_refusal(identity.subject_code, identity.paper_number)


def _stored_identities(
    row: TeacherPaperRow, detected: _PaperIdentity | None = None
) -> list[_PaperIdentity]:
    """Every subject/paper a paper is known by: detected scan, saved scheme, saved grade.

    Each is checked against the catalogue on its own: one allowed identity never
    vouches for another that names a retired subject or a practical paper.
    """
    candidates: list[_PaperIdentity | None] = [
        detected or row.metadata,
        row.mark_scheme.metadata if row.mark_scheme else None,
        row.report.correction.metadata if row.report else None,
    ]
    return [identity for identity in candidates if identity is not None]


def _run_grading_job(
    paper_id: uuid.UUID,
    settings: Settings,
    repo: TeacherPaperRepository,
    storage: StorageBackend,
    history_store: HistoryStoreProtocol,
    gemini_client: GeminiClient,
    corpus: SchemeCorpusRepository,
    *,
    catalogue: CatalogueService,
    job: MeteredJob,
    claim_token: datetime | None,
) -> None:
    """Detect, resolve, extract and mark one paper on this instance's pool. Never raises.

    Runs on :data:`_grading_pool`, not the request that triggered it (upload or
    regrade): the caller has already claimed the run via ``claim_run`` and
    returned, so nothing here holds a request open. Every state change this
    makes is written to the row, not to process memory, so any instance's
    ``GET /papers/{id}`` sees it — including one that never ran this job.

    ``corpus`` is the scheme-corpus repository (spec §4.3): the fallback
    ``resolve_mark_scheme`` (shared with the student portal) consults when no
    scheme was attached alongside this scan.

    Failures are recorded on the row rather than raised: the caller is a pool
    worker with nobody to catch them, and every polling route reads
    :func:`_row_error` for exactly this reason.

    Sets :data:`~lemely.runtime.events.current_run_id` to ``str(paper_id)`` for
    the whole call (spec §4.5, DS10): every bus event this thread publishes —
    directly, or via ``extract_answers``/``grade_paper`` below — carries this
    paper's id, and :func:`_track_progress`'s own queue is subscribed scoped
    to the same id, so a second run on this instance (or, once
    :data:`_grading_pool` grows past one worker, a concurrent one on another)
    cannot mix progress counters with this one.

    ``job`` was reserved by the request that claimed the run (billing spec §5.7).
    Its cost scope opens here, on the pool thread, because a pool task does not
    inherit the request's context; ``with job.run():`` encloses every paid call
    (and ``script_cost_scope``), and the work joins nothing it started before the
    block exits, so the total it reads is complete. A run that fails, finds no
    paper, finds the paper deleted mid-run, or resolves no scheme is released,
    never charged (billing spec §2.4). The progress tracker thread makes no paid
    call, so it stays outside the scope. A failure in the setup before the scope
    opens releases the hold too.

    ``claim_token`` is the ``run_started_at`` the winning ``claim_run`` stamped.
    Nothing writes to a row while its job waits in the pool's queue, so after
    the stale window the console offers a re-run, and that re-run reclaims the
    row with a new token and queues its own job. Every write that ends the run
    is conditional on the token, in the repository: ``confirm_run`` before
    ``job.run()`` opens (a superseded job is released without touching the
    ledger, and a job that waited past the stale window refreshes its row in the
    same statement, so it cannot be reclaimed before its first write); ``finish``
    under its row lock (a superseded run abandons, charged 0); and every
    ``fail``, so a superseded run never marks the newer run's paper failed. One
    paper is never marked or charged twice. The token is the row's, not the
    job's: ``job.run()`` may replace the job id when it re-reserves.

    ``job.run()`` raises :class:`UsageBlocked` on entry when the hold expired
    while the job was queued and the chain can no longer cover it. Nothing is
    held then and no model call has been made; the paper fails with the sentence
    :func:`usage_blocked_message` gives for the reason, unless a newer run owns the
    row. A ledger that cannot restart the hold raises :class:`UsageUnavailable`
    instead: the same guard,
    and the paper fails with :data:`USAGE_UNAVAILABLE_MESSAGE` (charged 0, no model call).
    """
    from lemely.web.routers.student import require_scheme_paper_markable, resolve_mark_scheme
    from lemely.web.services.grading import (
        TEACHER_BINDING_HELD_MESSAGE,
        BindingHeldError,
        ensure_binding_allows_marking,
        extract_answers,
        grade_paper,
    )

    run_id_token = current_run_id.set(f"teacher:{paper_id}")
    progress_queue: queue.SimpleQueue[Event | None] | None = None
    try:
        progress_queue = bus.subscribe_queue(f"teacher:{paper_id}")
        stop = threading.Event()
        tracker = threading.Thread(
            target=_track_progress,
            args=(repo, paper_id, progress_queue, stop),
            daemon=True,
        )
        tracker.start()
    except BaseException:
        # `job.run()` has not opened yet, so nothing else would release the hold.
        if progress_queue is not None:
            bus.unsubscribe_queue(progress_queue)
        current_run_id.reset(run_id_token)
        job.release()
        raise
    try:
        # Before `job.run()`: a superseded job is released without a ledger extend
        # or re-reserve, and a confirmed one has just refreshed its row's liveness.
        try:
            confirmed = claim_token is not None and repo.confirm_run(paper_id, claim_token)
        except BaseException:
            # `job.run()` has not opened, so nothing else would release the hold.
            job.release()
            raise
        if not confirmed:
            log.info("teacher_grade_superseded", paper_id=str(paper_id), at="start")
            job.release()
            return
        with job.run():
            row = repo.get(paper_id)
            if row is None:
                job.abandon()
                return
            with tempfile.TemporaryDirectory() as tmp:
                tmp_dir = Path(tmp)
                scan_dest = tmp_dir / Path(row.storage_path).name
                scan_path = _download_to(
                    storage, settings.storage.bucket, row.storage_path, scan_dest
                )
                sibling: Path | None = None
                if row.scheme_storage_path is not None:
                    # A scheme attached alongside the scan on upload — always
                    # preferred by `resolve_mark_scheme` over a corpus lookup.
                    sibling = _download_to(
                        storage,
                        settings.storage.bucket,
                        row.scheme_storage_path,
                        tmp_dir / "mark_scheme.pdf",
                    )
                metadata = row.metadata

                with script_cost_scope(settings, script_key=f"teacher_paper:{paper_id}"):
                    # Detection is advisory: it names the card and helps the resolver
                    # match the parsed-scheme corpus, but a paper with an attached
                    # scheme marks fine without it. A failure here must not cost the
                    # teacher their marks, so it is warned about and stepped over.
                    #
                    # A batch paper whose cover has not been read yet is linked to a
                    # student in the same single call that detects its exam
                    # (`read_and_match`); that call never raises and logs no name, so
                    # its failures are recorded on the paper (`read_failed`), not here.
                    linking = row.batch_id is not None and row.link_state is None
                    detection = _detection_available(settings)
                    if linking and not detection:
                        record_unread(paper_id, repo)
                    elif detection and (linking or metadata is None):
                        try:
                            extractor = ScanMetadataExtractor(gemini_client)
                            if linking:
                                metadata = read_and_match(
                                    paper_id,
                                    scan_path,
                                    repo=repo,
                                    extractor=extractor,
                                    known=metadata,
                                )
                            else:
                                metadata = extractor(scan_path)
                                repo.set_metadata(paper_id, metadata)
                        except Exception as exc:
                            if linking:
                                fail_cover_read(paper_id, repo, exc)
                            else:
                                log.error(
                                    "teacher_detection_failed",
                                    paper_id=str(paper_id),
                                    error_type=type(exc).__name__,
                                )
                                bus.publish(
                                    EventType.WARNING,
                                    paper_id=str(paper_id),
                                    message=DETECTION_FAILED_MESSAGE,
                                )

                    # Retired subjects are read-only, practical papers unmarkable, and a paper
                    # outside its subject's window (too old, no public scheme yet) is refused
                    # with its own sentence: refused from the scan's identity, then (below) from
                    # the attached scheme's cover when the scan names none, and once more from
                    # the scheme that resolves (a scheme can differ from its scan). Nothing is
                    # charged.
                    picked = metadata or row.metadata

                    def refused(identity: _PaperIdentity | None) -> bool:
                        reason = (
                            _identity_refusal(
                                catalogue,
                                identity,
                                judge_window=identity is picked,
                                own_scheme=sibling is not None,
                            )
                            if identity is not None
                            else None
                        )
                        if reason is None:
                            return False
                        # A regrade's earlier grade stays visible; only the re-mark is refused.
                        repo.refuse(paper_id, reason, run_token=claim_token)
                        job.abandon()
                        return True

                    if any(refused(identity) for identity in _stored_identities(row, metadata)):
                        return

                    # A scan whose exam could not be read is placed by the scheme attached beside
                    # it, read for its paper code alone (free) and decided the same way, before
                    # that scheme is parsed: its parse can reach a paid model call. A scheme that
                    # names no paper is never parsed blind (owner decision 98). A paper that
                    # already holds its parsed scheme (a regrade) parses nothing, so reads nothing.
                    if metadata is None and row.mark_scheme is None and sibling is not None:
                        try:
                            require_scheme_paper_markable(catalogue, sibling)
                        except PaperRefusedError as exc:
                            repo.refuse(paper_id, str(exc), run_token=claim_token)
                            job.abandon()
                            return

                    repo.set_stage(paper_id, "scheme")
                    scheme = row.mark_scheme or resolve_mark_scheme(
                        sibling, corpus, settings, gemini_client, metadata=metadata
                    )
                    if scheme is not None and refused(scheme.metadata):
                        return
                    if scheme is None:
                        repo.fail(paper_id, NO_SCHEME_MESSAGE, run_token=claim_token)
                        job.abandon()
                        return
                    repo.set_mark_scheme(paper_id, scheme)

                    repo.set_stage(paper_id, "extract")
                    extracted = extract_answers(scan_path, scheme, gemini_client=gemini_client)
                    ensure_binding_allows_marking(extracted)

                    repo.set_stage(paper_id, "mark")
                    # `student_id=None`/`history_store=None`: grading never writes a
                    # history entry itself. The marks live on this row. A paper in a
                    # released batch with a linked student gets its student-visible
                    # attempt from `finish` (`sync_released_attempt_in`), in the same
                    # transaction.
                    # integrity_settings: the operator's [integrity], as the student
                    # upload already passes (#259).
                    report = grade_paper(
                        scheme,
                        extracted,
                        gemini_client=gemini_client,
                        student_id=None,
                        history_store=None,
                        integrity_settings=settings.integrity,
                        options=settings.grading.marking_options(),
                        scan_path=scan_path,
                    )
                # Checks the token under the row lock: a superseded run raises and
                # writes nothing, and `job.run()` releases it (charged 0).
                repo.finish(paper_id, report, run_token=claim_token)
    except UsageBlocked as exc:
        # From `job.run()` entry, before any work: see the docstring.
        log.warning("teacher_grade_usage_blocked", paper_id=str(paper_id), reason=exc.reason.value)
        message = usage_blocked_message(
            exc.reason, assistant=job.ctx.request.assistant_member_id is not None
        )
        repo.fail(paper_id, message, run_token=claim_token)
    except UsageUnavailable:
        # From `job.run()` entry too: the ledger could not restart the queued hold, so the
        # run failed closed before any model call and charged nothing. A plain sentence, not
        # "Grading failed: ...", and the same superseded-run guard as the block above.
        log.warning("teacher_grade_usage_unavailable", paper_id=str(paper_id))
        repo.fail(paper_id, USAGE_UNAVAILABLE_MESSAGE, run_token=claim_token)
    except TeacherRunSupersededError:
        # A re-run took the paper while this run graded it: its report was not saved,
        # and the row belongs to the newer run.
        log.info("teacher_grade_superseded", paper_id=str(paper_id), at="finish")
    except TeacherPaperDeletedError:
        # The teacher deleted the paper mid-run. Delete already ended the run
        # on the row, and `fail` would be a no-op on it anyway: this is an
        # outcome, not a grading failure.
        log.info("teacher_grade_paper_deleted", paper_id=str(paper_id))
    except BindingHeldError as exc:
        # The binding gate rejected this paper: it fails closed with the fixed
        # sentence, without the "Grading failed:" prefix. The reasons stay in
        # the log.
        log.warning(
            "binding_held",
            paper_id=str(paper_id),
            verdict=exc.verdict,
            stage=exc.stage,
            failed_checks=exc.failed_check_ids,
            reasons=exc.reasons,
        )
        repo.fail(paper_id, TEACHER_BINDING_HELD_MESSAGE, run_token=claim_token)
    except Exception as exc:
        # Marking is a long Gemini/parser call chain and can genuinely fail.
        # Recording it as a terminal state is the whole difference between a
        # console that says so and one that shows "Queued" until someone reads
        # the server log. Only the exception's type is logged and a fixed
        # sentence stored: `str(exc)` and a traceback both print the
        # parameters of a failed `report_json` write, which hold the student's
        # answers (a dropped connection or a bad value reaches here).
        log.error("teacher_grade_failed", paper_id=str(paper_id), error_type=type(exc).__name__)
        repo.fail(paper_id, GRADING_FAILED_MESSAGE, run_token=claim_token)
    finally:
        # Unsubscribe first, so nothing else can be queued behind the stop flag.
        bus.unsubscribe_queue(progress_queue)
        stop.set()
        current_run_id.reset(run_id_token)


def _start_run_if_claimed(
    paper_id: uuid.UUID,
    settings: Settings,
    repo: TeacherPaperRepository,
    storage: StorageBackend,
    history_store: HistoryStoreProtocol,
    gemini_client: GeminiClient,
    corpus: SchemeCorpusRepository,
    *,
    catalogue: CatalogueService,
    job: MeteredJob,
    first_run_only: bool = False,
) -> bool:
    """Claim the run on the row; if this instance won, submit it to the local pool.

    ``claim_run`` is the one conditional ``UPDATE`` that replaces the old
    ``_jobs_lock``/job-registry pair (spec §4.2): exactly one caller — on this
    instance or another — ever wins the race for a given paper, so a regrade
    fired from two browser tabs, or two Cloud Run instances answering the same
    request, cannot double-mark the same scan.

    ``first_run_only`` narrows the claim to a paper no run has ever claimed
    (``claim_first_run``), for a retried upload: ``claim_run`` also takes a
    ``failed`` or ``complete`` paper (a regrade), which a retry must never do.

    A lost claim releases ``job``'s hold: the request that won holds its own. A
    won claim hands ``job`` and the claim's ``run_started_at`` token to the pool,
    whose run settles or releases it (a superseded run releases). A job
    queued behind the pool's one worker that never runs (the instance stops
    first) keeps its hold until the usage sweeper expires it at the job's
    ``expires_at`` (the action's timeout plus slack), which releases it uncharged.
    """
    claimed = repo.claim_first_run(paper_id) if first_run_only else repo.claim_run(paper_id)
    if not claimed:
        job.release()
        return False
    # The token the claim just stamped. Read straight after winning: another claim
    # can only take the row once its `updated_at` is a stale window old.
    claim_token = repo.run_token(paper_id)
    _grading_pool.submit(
        _run_grading_job,
        paper_id,
        settings,
        repo,
        storage,
        history_store,
        gemini_client,
        corpus,
        catalogue=catalogue,
        job=job,
        claim_token=claim_token,
    )
    return True


# ---------------------------------------------------------------------------
# Shared helpers.
# ---------------------------------------------------------------------------


def _safe_upload_name(filename: str | None, fallback: str) -> str:
    """Thin wrapper over :func:`lemely.web.upload_utils.safe_upload_name`.

    Kept as a module-level name so the shared basename-sanitisation is reachable
    at the same call site the teacher routes already use.
    """
    return safe_upload_name(filename, fallback)


def _session_label(session_month: str, session_year: int | None) -> str:
    """Render a session as ``"May/June 2020"`` (or just the month when no year)."""
    if session_year is not None:
        return f"{session_month} {session_year}"
    return session_month


def _detected_fields(metadata: ExamMetadata) -> list[DetectedFieldDTO]:
    """Flatten :class:`ExamMetadata` into the grading console's detected-field rows."""
    return [
        DetectedFieldDTO(key="Subject code", value=metadata.subject_code),
        DetectedFieldDTO(key="Paper", value=f"Paper {metadata.paper_number}"),
        DetectedFieldDTO(key="Session", value=metadata.session_month),
        DetectedFieldDTO(key="Variant", value=f"Variant {metadata.paper_variant}"),
        DetectedFieldDTO(
            key="Year",
            value=str(metadata.session_year) if metadata.session_year else "—",
        ),
    ]


def _paper_kind(report: AccuracyReport | None) -> PaperKind:
    """Classify a paper: ``review`` when it needs teacher eyes, else ``graded``."""
    if report is None:
        return "queued"
    return "review" if report.correction.needs_teacher_review else "graded"


def _detection_available(settings: Settings) -> bool:
    """Whether scan-metadata detection can run at all (its model's provider key is configured)."""
    return llm_key_configured(settings, "scan_metadata")


def _mean(values: list[float]) -> float | None:
    """Return the arithmetic mean rounded to 2 dp, or ``None`` for an empty list."""
    if not values:
        return None
    return round(sum(values) / len(values), 2)


def _graded_pipeline_steps(report: AccuracyReport) -> list[PipelineStepDTO]:
    """Derive the five pipeline steps from a completed grade result.

    Counts are the real per-question totals: total questions, questions marked,
    and questions clearing the review-confidence threshold. All ``done`` after a
    completed grade (the pipeline ran to the boundary-resolution stage).

    Deliberately a *different* list from :func:`_live_pipeline_steps`: this one
    reports what the finished run found (how many questions cleared the
    confidence threshold, whether boundaries resolved), which is analysis that
    does not exist yet while a paper is still being marked. Reusing one list for
    both would mean either dropping the confidence/boundary counts from the
    graded view or inventing them for the running one.
    """
    questions = report.correction.questions
    total = len(questions)
    # Task #36: `marker_scored`, not `!= "missing"`. This was the third
    # genuinely-different formulation of the same question and the only one that
    # counted an unscored question as marked -- `"dropped"` (US-038) and
    # `"blank"` (US-039) both mean no marker formed an opinion, and
    # `0038_marker_source_dropped`'s own docstring predicted this call site would
    # need widening once the enum could express them.
    marked = sum(1 for q in questions if marker_scored(q.marker_source))
    # Finding F (US-039 consumer-fixes brief): count over the same population
    # `/grading/queue` uses (`review_reasons_for`), not a second copy of the
    # `>= _REVIEW_CONFIDENCE` threshold rule. A genuine blank has
    # `confidence_score == 0.0`, which used to count it as a confidence-check
    # failure here while the queue -- correctly, per the US-039 exemption --
    # reports zero rows for it. This label means "needs no human check", so
    # it must agree with the one place that actually decides that.
    #
    # Minor F (final-branch-review): that fix left the denominator at `total`,
    # so a paper with 8 unattempted parts and 2 clean marks read
    # "Confidence check 10 / 10" -- every one of the 8 blanks/dropped/missing
    # questions is exempt from review, which the count then reported as
    # having *passed* a check that never ran on it. `_paper_summary`'s
    # confidence minimum (below) already narrows to `marker_scored` for the
    # same reason; narrow this count the same way so the two card-facing
    # confidence figures rest on the same population and neither implies more
    # was checked than was.
    confident = sum(
        1
        for q in questions
        if marker_scored(q.marker_source) and next(review_reasons_for(q), None) is None
    )
    return [
        PipelineStepDTO(label="Scan ingested", count=f"{total} / {total}", state="done"),
        PipelineStepDTO(label="Handwriting read", count=f"{total} / {total}", state="done"),
        PipelineStepDTO(label="Mark scheme aligned", count=f"{marked} / {total}", state="done"),
        PipelineStepDTO(label="Confidence check", count=f"{confident} / {marked}", state="done"),
        PipelineStepDTO(label="Grade boundaries", count=f"{total} / {total}", state="done"),
    ]


def _live_pipeline_steps(row: TeacherPaperRow) -> list[PipelineStepDTO]:
    """Derive the pipeline for a paper that has not finished grading.

    Stages before the current one are ``done``, the current one is ``active``,
    and the rest are ``idle`` — read straight off the row's own ``stage``, which
    :func:`_track_progress` and :func:`_run_grading_job` keep in step with the
    run. ``count`` carries the real ``current / total`` question counter when
    the running stage published one, and is blank otherwise: a fabricated
    denominator on a stage that has not started would be the invented progress
    this console exists to avoid.

    Nothing is ``active`` for a ``queued`` row (it is waiting for a worker, not
    running) or a ``failed``/stale one — such a row freezes on the stage it
    stopped at, so the panel shows how far the run actually got instead of
    resetting to zero or claiming to still be working.

    A run waiting for the marking-run slot (:data:`_QUEUED_STAGE`) is at the
    extract step, which says :data:`_QUEUED_COUNT` in its counter's place. A
    row that died while it waited (failed, or stale) freezes on that step with
    no counter: it is not waiting for anything any more.
    """
    order = [stage for stage, _label in _JOB_STAGES]
    waiting = row.stage == _QUEUED_STAGE
    stage = "extract" if waiting else row.stage
    current = order.index(stage) if stage in order else 0
    running = row.status is UploadStatus.processing and not row.stale
    steps = [
        # The bytes are in object storage before the job is even submitted, so
        # this is genuinely done in every state a live pipeline is rendered for.
        PipelineStepDTO(label="Scan received", count="", state="done"),
    ]
    for index, (_stage, label) in enumerate(_JOB_STAGES):
        if index < current:
            state: Literal["done", "active", "idle"] = "done"
        elif index == current and running:
            state = "active"
        else:
            state = "idle"
        count = ""
        if index == current and waiting and running:
            count = _QUEUED_COUNT
        elif index == current and row.progress is not None:
            count = f"{row.progress[0]} / {row.progress[1]}"
        steps.append(PipelineStepDTO(label=label, count=count, state=state))
    return steps


def _latest_records(history_store: HistoryStoreProtocol) -> list[PaperRecord]:
    """Return the most-recent :class:`PaperRecord` per student across all history."""
    latest: list[PaperRecord] = []
    for student_id in history_store.list_students():
        history = history_store.load(student_id)
        if history.records:
            latest.append(history.records[-1])
    return latest


def _student_delta(history: StudentHistory) -> float | None:
    """Percentage delta of the latest paper vs. the prior same-paper attempt.

    Data-backed via :func:`compare_performance`; ``None`` when there is no prior
    attempt of the same subject+paper.

    Paper comparison, so grade-bearing records only (``docs/quiz-model.md``
    §5). Left unfiltered, a quiz would both stand in as "the latest paper" and
    be matched as a prior attempt of "Paper 1/1" — the synthetic paper number
    the marking call needed — comparing a topic quiz against a real paper.
    """
    records = grade_bearing(history.records)
    if not records:
        return None
    latest = records[-1]
    prior = StudentHistory(student_id=history.student_id, records=records[:-1])
    return compare_performance(prior, latest).percentage_delta


# ---------------------------------------------------------------------------
# Grading console.
# ---------------------------------------------------------------------------


async def _start_run_a_failed_upload_left_unstarted(
    paper_id: uuid.UUID,
    actor: TeamActor,
    settings: Settings,
    repo: TeacherPaperRepository,
    storage: StorageBackend,
    history_store: HistoryStoreProtocol,
    gemini_client: GeminiClient,
    corpus: SchemeCorpusRepository,
    meter: UsageMeter,
    catalogue: CatalogueService,
) -> None:
    """Start the run of a paper an earlier request committed but never began marking.

    The first request's row was stored and its claim raised before it won (the hold was
    given back, the client saw a 500), so its retry finds a ``pending`` paper no run has
    claimed. This holds the estimate again and starts that run; nothing is read or stored.
    ``claim_first_run`` is one conditional ``UPDATE`` that admits only such a paper, so a retry
    that races the first request, or another retry, starts exactly one run, even when the
    first request's run has already ended: a lost claim releases the retry's hold. A run that
    won its claim and then failed to reach the pool is not covered here: its paper is
    ``processing``, so this finds nothing to start.

    ``awaiting_first_run`` is only the cheap look that spares a retry of a paper whose run is
    under way a hold; the claim is what decides.
    """
    if not await anyio.to_thread.run_sync(repo.awaiting_first_run, paper_id):
        return
    usage = await anyio.to_thread.run_sync(
        meter.authorize, request_from_team(actor, MeteredAction.MARK_PAPER)
    )
    job = await anyio.to_thread.run_sync(meter.reserve, usage)
    try:
        _start_run_if_claimed(
            paper_id,
            settings,
            repo,
            storage,
            history_store,
            gemini_client,
            corpus,
            catalogue=catalogue,
            job=job,
            first_run_only=True,
        )
    except BaseException:
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(job.release)
        raise


@router.post("/papers/upload", response_model=UploadResponseDTO)
async def upload_paper(
    actor: Annotated[TeamActor, Depends(_TEAM_MARK)],
    settings: Annotated[Settings, Depends(get_settings)],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
    gemini_client: Annotated[GeminiClient, Depends(get_gemini_client)],
    corpus: Annotated[SchemeCorpusRepository, Depends(get_scheme_corpus_repo)],
    batches: Annotated[UploadBatchRepository, Depends(get_upload_batch_repo)],
    catalogue: Annotated[CatalogueService, Depends(get_catalogue_service)],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
    scan: Annotated[UploadFile, File()],
    mark_scheme: Annotated[UploadFile | None, File()] = None,
    crops: Annotated[str | None, Form()] = None,
    batch_id: Annotated[uuid.UUID | None, Form()] = None,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> UploadResponseDTO:
    """Store the scan (+ optional scheme) in object storage, insert the row, start marking.

    The paper joins the upload batch ``batch_id`` (the uploader's own and still open, else a
    404 or 409 before anything is stored), or a batch of one made with it. A paper with no
    scheme of its own takes the batch's.

    ``Idempotency-Key`` is optional but, when sent, dedupes retries of the *same* upload for the
    uploader: a hit returns the first paper with this same 200 shape, before anything is read,
    stored, held or started, so a retried upload makes no second paper, scan object or run. Two
    requests that race with one key make one paper: the loser removes the objects it stored
    (every request names its own keys, so the winner's scan is never the one removed), gives its
    hold back and answers with the winner's paper. A paper deleted since frees its key.

    Keys: ``teacher/{uploaded_by}/{paper_id}/{safe_name}`` and a fixed
    ``mark_scheme.pdf`` sibling (spec §4.1). ``jobId`` equals ``paperId`` — the
    job registry is gone, the row is the job. ``detected`` stays empty
    (D6.13): detection runs inside the job, not this request.

    **This endpoint does no Gemini work (D6.13)**, and its two
    ``storage.upload`` calls run off the event loop via
    ``anyio.to_thread.run_sync``: this is ``async def`` (FastAPI runs it on
    uvicorn's single event loop rather than in a worker thread), and a
    blocking network call made inline here would freeze every other request
    in the process — health checks included — for as long as it took, exactly
    the shape decision D6.13 removed from this route once already.

    Metered as ``mark_paper`` (billing spec §5.7): the estimate is held after the
    scan is validated (a rejected scan costs nothing) and before anything is
    stored, so a 402 leaves no object, no row and no pool job. Any failure
    between the hold and the pool submit releases it. Under the acting-teacher
    header the lead pays, within the assistant's cap (R4).
    """
    auth = actor.auth
    uploaded_by, _ = _viewer(auth)
    if idempotency_key is not None and not IDEMPOTENCY_KEY_RE.fullmatch(idempotency_key):
        raise HTTPException(status_code=422, detail="Malformed Idempotency-Key header")
    try:
        page_crops = parse_page_crops(crops)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if idempotency_key is not None:
        first = await anyio.to_thread.run_sync(
            functools.partial(
                repo.find_by_idempotency_key, uploaded_by=uploaded_by, key=idempotency_key
            )
        )
        if first is not None:
            await _start_run_a_failed_upload_left_unstarted(
                first,
                actor,
                settings,
                repo,
                storage,
                history_store,
                gemini_client,
                corpus,
                meter,
                catalogue,
            )
            return UploadResponseDTO(jobId=str(first), paperId=str(first), detected=[])
    batch: BatchRow | None = None
    if batch_id is not None:
        try:
            batch = await anyio.to_thread.run_sync(
                functools.partial(batches.get_for_upload, batch_id, actor_id=uploaded_by)
            )
        except (BatchNotFoundError, BatchReleasedError) as exc:
            raise _batch_unavailable(exc, str(batch_id)) from None
    paper_id = uuid.uuid4()
    prefix = f"teacher/{uploaded_by}/{paper_id.hex}"

    scan_bytes = await scan.read()
    check_upload_cap(scan_bytes, max_bytes=_MAX_UPLOAD_BYTES, content_type=scan.content_type)
    await anyio.to_thread.run_sync(check_scan_geometry, scan_bytes, scan.content_type)
    # Billing spec §5.7: validated inputs first (rejects cost nothing), then hold the
    # estimate before storing anything. Off the event loop: both calls hit Postgres.
    usage = await anyio.to_thread.run_sync(
        meter.authorize, request_from_team(actor, MeteredAction.MARK_PAPER)
    )
    job = await anyio.to_thread.run_sync(meter.reserve, usage)
    try:
        scan_key = f"{prefix}/{scan_object_name(scan.filename)}"
        await anyio.to_thread.run_sync(
            storage.upload, settings.storage.bucket, scan_key, scan_bytes, scan.content_type
        )

        scheme_key: str | None = None
        own_scheme_key: str | None = None
        if mark_scheme is not None:
            # Fixed server-side name, deliberately NOT the sanitised client
            # basename: today's `resolve_mark_scheme` locates an attached scheme
            # by looking for a sibling called exactly `mark_scheme.pdf` next to
            # the scan — the same contract `routers/student.py` writes to.
            scheme_bytes = await mark_scheme.read()
            check_upload_cap(
                scheme_bytes, max_bytes=_MAX_UPLOAD_BYTES, content_type=mark_scheme.content_type
            )
            scheme_key = f"{prefix}/{SCHEME_OBJECT_NAME}"
            await anyio.to_thread.run_sync(
                storage.upload,
                settings.storage.bucket,
                scheme_key,
                scheme_bytes,
                mark_scheme.content_type,
            )
            own_scheme_key = scheme_key
        elif batch is not None:
            scheme_key = batch.scheme_storage_path

        try:
            created_id = await anyio.to_thread.run_sync(
                functools.partial(
                    repo.create,
                    paper_id=paper_id,
                    uploaded_by=uploaded_by,
                    storage_path=scan_key,
                    scheme_storage_path=scheme_key,
                    original_filename=_safe_upload_name(scan.filename, "scan.pdf"),
                    content_type=scan.content_type,
                    byte_size=len(scan_bytes),
                    batch_id=batch_id,
                    own_batch=batch_id is None,
                    page_crops=[c.model_dump(mode="json") for c in page_crops],
                    idempotency_key=idempotency_key,
                )
            )
        except (BatchNotFoundError, BatchReleasedError) as exc:
            # The batch was released (or removed) after the check above: drop what this
            # request stored. The batch's own scheme is not this request's to delete.
            await _discard_objects(storage, settings.storage.bucket, scan_key, own_scheme_key)
            raise _batch_unavailable(exc, str(batch_id)) from None
        if created_id != paper_id:
            # A concurrent request with the same key won the insert: its row is the paper. What
            # this request stored sits under its own ``paper_id`` and is referenced by nothing
            # (the winner's scan is another object, left alone), no run is started for it, and
            # its hold is given back like any other failure's.
            await _discard_objects(storage, settings.storage.bucket, scan_key, own_scheme_key)
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(job.release)
            return UploadResponseDTO(jobId=str(created_id), paperId=str(created_id), detected=[])
        # Marking starts here, not when a browser asks for it. A teacher who
        # uploads and immediately closes the tab still gets a graded paper.
        _start_run_if_claimed(
            paper_id,
            settings,
            repo,
            storage,
            history_store,
            gemini_client,
            corpus,
            catalogue=catalogue,
            job=job,
        )
    except BaseException:
        # A ledger transaction: off the event loop (D6.13), and shielded so a
        # cancelled request still releases its hold.
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(job.release)
        raise
    return UploadResponseDTO(jobId=str(paper_id), paperId=str(paper_id), detected=[])


# ---------------------------------------------------------------------------
# Bulk upload: batches, the student picker, release (cover linking).
# ---------------------------------------------------------------------------

_NOT_UPLOADER = "Only the person who uploaded this can do that."
_NOT_YOUR_STUDENT = "That student is not in your classes."
_BATCH_RELEASED = "This batch has been released, so it takes no more papers."
_STUDENT_TAKEN = "Another paper in this batch is already linked to that student."
_PAPER_GONE = "This paper was deleted."
_NOT_IN_BATCH = "This paper is not part of an upload batch."
_COVER_NOT_FAILED = "This cover is not waiting for another try."
_NOTHING_TO_RELEASE = "No paper in this batch is ready to release yet."


def _batch_unavailable(exc: Exception, batch_id: str) -> HTTPException:
    """The refusal for a batch the caller cannot add to: unknown or not theirs, or released."""
    if isinstance(exc, BatchReleasedError):
        return HTTPException(status_code=409, detail=_BATCH_RELEASED)
    return HTTPException(status_code=404, detail=f"Unknown batch: {batch_id}")


async def _discard_objects(storage: StorageBackend, bucket: str, *keys: str | None) -> None:
    """Remove the objects a refused upload stored. A failure is logged, never raised."""
    for key in keys:
        if key is None:
            continue
        try:
            await anyio.to_thread.run_sync(storage.delete, bucket, key)
        except ExternalServiceError as exc:
            log.warning("upload_discard_failed", error_type=type(exc).__name__)


def _require_own_paper(
    repo: TeacherPaperRepository, auth: AuthContext, paper_id: str
) -> TeacherPaperRow:
    """The caller's own paper. A platform admin or a school admin gets 403; a stranger, 404."""
    viewer_id, viewer_role = _viewer(auth)
    if viewer_role is Role.platform_admin:
        raise HTTPException(status_code=403, detail=_NOT_UPLOADER)
    row = _require_paper(repo, auth, paper_id)
    if row.uploaded_by != viewer_id:
        raise HTTPException(status_code=403, detail=_NOT_UPLOADER)
    return row


def _readable_batch(batches: UploadBatchRepository, auth: AuthContext, batch_id: str) -> BatchRow:
    """The batch the caller may read: its uploader, or a school admin of their school.

    A platform admin has no access (403); an unknown, malformed or hidden id is one 404.
    """
    viewer_id, viewer_role = _viewer(auth)
    if viewer_role is Role.platform_admin:
        raise HTTPException(status_code=403, detail=_NOT_UPLOADER)
    unknown = HTTPException(status_code=404, detail=f"Unknown batch: {batch_id}")
    try:
        target = uuid.UUID(batch_id)
    except ValueError:
        raise unknown from None
    batch = batches.get_visible(target, viewer_id, viewer_role)
    if batch is None:
        raise unknown
    return batch


def _roster_by_id(
    repo: TeacherPaperRepository, teacher_id: uuid.UUID
) -> dict[uuid.UUID, RosterStudent]:
    return {s.student_id: s for s in repo.roster_with_classes(teacher_id)}


def _options_for(repo: TeacherPaperRepository, row: TeacherPaperRow) -> StudentOptionsDTO:
    """The picker for ``row``: its link now, and the uploader's roster to choose from."""
    roster = repo.roster_with_classes(row.uploaded_by)
    link = effective_link(row, {s.student_id: s for s in roster})
    return student_options(row, roster, link)


@router.post("/papers/batches", status_code=201, response_model=BatchCreatedDTO)
async def create_batch(
    actor: Annotated[TeamActor, Depends(_TEAM_MARK)],
    settings: Annotated[Settings, Depends(get_settings)],
    batches: Annotated[UploadBatchRepository, Depends(get_upload_batch_repo)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
    mark_scheme: Annotated[UploadFile | None, File()] = None,
) -> BatchCreatedDTO:
    """Open a batch for a bulk upload, with an optional mark scheme its papers share.

    The scheme goes to ``teacher/{uploader}/batches/{batch_id}/mark_scheme.pdf`` before the row
    that names it, so a row never points at a missing object; a failed insert removes it again.
    """
    uploaded_by, _ = _viewer(actor.auth)
    batch_id = uuid.uuid4()
    scheme_key: str | None = None
    if mark_scheme is not None:
        scheme_bytes = await mark_scheme.read()
        check_upload_cap(
            scheme_bytes, max_bytes=_MAX_UPLOAD_BYTES, content_type=mark_scheme.content_type
        )
        scheme_key = f"teacher/{uploaded_by}/batches/{batch_id.hex}/mark_scheme.pdf"
        await anyio.to_thread.run_sync(
            storage.upload,
            settings.storage.bucket,
            scheme_key,
            scheme_bytes,
            mark_scheme.content_type,
        )
    try:
        await anyio.to_thread.run_sync(
            functools.partial(
                batches.create,
                uploaded_by=uploaded_by,
                scheme_storage_path=scheme_key,
                batch_id=batch_id,
            )
        )
    except Exception:
        await _discard_objects(storage, settings.storage.bucket, scheme_key)
        raise
    return BatchCreatedDTO(batchId=str(batch_id))


@router.get("/papers/batches/{batch_id}", response_model=BatchDTO)
def read_batch(
    batch_id: str,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
    batches: Annotated[UploadBatchRepository, Depends(get_upload_batch_repo)],
) -> BatchDTO:
    """A batch and its live papers. A school admin reads it without links or counts."""
    batch = _readable_batch(batches, auth, batch_id)
    viewer_id, _ = _viewer(auth)
    is_uploader = batch.uploaded_by == viewer_id
    rows = repo.list_batch(batch.id)
    roster = (
        _roster_by_id(repo, viewer_id) if is_uploader and any(r.student_id for r in rows) else {}
    )
    return batch_dto(
        batch,
        rows,
        roster,
        show_links=is_uploader,
        class_results=batch_class_results(batch, rows, viewer_id, repo=repo),
    )


@router.post("/papers/batches/{batch_id}/release", response_model=BatchDTO)
def release_batch(
    batch_id: str,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
    batches: Annotated[UploadBatchRepository, Depends(get_upload_batch_repo)],
) -> BatchDTO:
    """Release the batch's marking to its linked students. Uploader only; repeatable.

    Each paper's student copy is written on its own: one that fails is logged by paper and
    error type and shown as "not shown yet" (``notShown``), and never stops the rest. A second
    call changes nothing that already worked and retries what did not.

    The first release of a batch with no paper ready (none finished and linked to a student) is a
    409 ``nothing_to_release`` and releases nothing, so a stale client cannot close a batch over an
    empty set. A batch that is released already is never refused: a repeat call is the retry.
    """
    batch = _readable_batch(batches, auth, batch_id)
    viewer_id, _ = _viewer(auth)
    if batch.uploaded_by != viewer_id:
        raise HTTPException(status_code=403, detail=_NOT_UPLOADER)
    roster = _roster_by_id(repo, viewer_id)
    try:
        # Readiness is asked under the batch lock that closes it, so a link declined in
        # another tab cannot slip in between the check and the release.
        released = batches.release(
            batch.id,
            actor_id=viewer_id,
            ready=lambda: ready_to_release(repo.list_batch(batch.id), roster) > 0,
        )
    except BatchNotFoundError:
        raise HTTPException(status_code=404, detail=f"Unknown batch: {batch_id}") from None
    except NothingToReleaseError:
        raise HTTPException(
            status_code=409,
            detail={"code": "nothing_to_release", "message": _NOTHING_TO_RELEASE},
        ) from None
    for row in repo.list_batch(batch.id):
        try:
            repo.sync_released_attempt(row.id)
        except ReleasedAttemptSyncError as exc:
            log.warning(
                "release_student_copy_failed", paper_id=str(row.id), error_type=type(exc).__name__
            )
    rows = repo.list_batch(batch.id)
    return batch_dto(
        released,
        rows,
        roster,
        class_results=batch_class_results(released, rows, viewer_id, repo=repo),
    )


@router.get("/papers/{paper_id}/student-options", response_model=StudentOptionsDTO)
def get_student_options(
    paper_id: str,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
) -> StudentOptionsDTO:
    """The students the uploader can link this paper to: suggestions first, then the roster."""
    row = _require_own_paper(repo, auth, paper_id)
    if row.batch_id is None:
        raise HTTPException(status_code=409, detail=_NOT_IN_BATCH)
    return _options_for(repo, row)


@router.put("/papers/{paper_id}/student", response_model=StudentOptionsDTO)
def set_paper_student(
    paper_id: str,
    body: SetStudentBody,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
) -> StudentOptionsDTO:
    """Confirm the student for a paper, or ``null`` to decline linking. Uploader only.

    A student outside the uploader's classes is 403 with one fixed body whether or not they
    exist. The link and the student's copy commit together (released batches), so a failed copy
    is a 503 that leaves the link as it was.
    """
    row = _require_own_paper(repo, auth, paper_id)
    student = None if body.studentId is None else uuid.UUID(body.studentId)
    try:
        updated = repo.set_student(row.id, actor_id=row.uploaded_by, student_id=student)
    except StudentNotInClassesError:
        raise HTTPException(status_code=403, detail=_NOT_YOUR_STUDENT) from None
    except BatchStudentTakenError:
        raise HTTPException(status_code=409, detail=_STUDENT_TAKEN) from None
    except TeacherPaperDeletedError:
        raise HTTPException(status_code=409, detail=_PAPER_GONE) from None
    except ResultsLinkError:
        raise HTTPException(status_code=409, detail=_NOT_IN_BATCH) from None
    except ReleasedAttemptSyncError:
        raise HTTPException(status_code=503, detail=SYNC_FAILED) from None
    return _options_for(repo, updated)


@router.post("/papers/{paper_id}/cover/retry", status_code=202, response_model=LinkDTO)
def retry_cover_read(
    paper_id: str,
    actor: Annotated[TeamActor, Depends(_TEAM_MARK)],
    settings: Annotated[Settings, Depends(get_settings)],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
    gemini_client: Annotated[GeminiClient, Depends(get_gemini_client)],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
) -> LinkDTO:
    """Read the cover again after a failed read. Uploader only; once per failure.

    One conditional update clears ``read_failed``; only the caller that cleared it reads the
    cover (a paid model call), so a double click is 202 then 409.

    Metered as ``mark_paper`` (owner decision 33): the hold is taken before the failed read
    is cleared, so a 402 leaves the paper untouched and still retryable. A 409, or any failure
    before the pool thread takes the job, releases the hold. The pool thread settles the
    retry's actual cost. Under the acting-teacher header the lead pays, within the
    assistant's cap (R4).
    """
    row = _require_own_paper(repo, actor.auth, paper_id)
    job = meter.reserve(meter.authorize(request_from_team(actor, MeteredAction.MARK_PAPER)))
    try:
        retry_token = datetime.now(UTC)
        if not repo.reset_cover_read(row.id, actor_id=row.uploaded_by, retry_token=retry_token):
            raise HTTPException(status_code=409, detail=_COVER_NOT_FAILED)
        _grading_pool.submit(
            _run_cover_retry, row.id, settings, repo, storage, gemini_client, job, retry_token
        )
    except BaseException:
        job.release()
        raise
    return LinkDTO(state="reading")


@router.post("/papers/{paper_id}/show", response_model=BatchPaperDTO)
def show_paper_to_student(
    paper_id: str,
    auth: Annotated[AuthContext, Depends(get_auth_context)],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
    batches: Annotated[UploadBatchRepository, Depends(get_upload_batch_repo)],
) -> BatchPaperDTO:
    """Write the student's copy of a released paper again ("Show and retry"). Idempotent."""
    row = _require_own_paper(repo, auth, paper_id)
    viewer_id, viewer_role = _viewer(auth)
    if row.batch_id is None:
        raise HTTPException(status_code=409, detail=_NOT_IN_BATCH)
    try:
        repo.sync_released_attempt(row.id)
    except ReleasedAttemptSyncError:
        raise HTTPException(status_code=503, detail=SYNC_FAILED) from None
    fresh = repo.get_visible(row.id, viewer_id=viewer_id, viewer_role=viewer_role)
    batch = batches.get_visible(row.batch_id, viewer_id, viewer_role)
    if fresh is None or batch is None:
        raise HTTPException(status_code=404, detail=f"Unknown paper: {paper_id}")
    return batch_paper_dto(
        fresh, _roster_by_id(repo, viewer_id), batch_released=batch.released_at is not None
    )


def _run_cover_retry(
    paper_id: uuid.UUID,
    settings: Settings,
    repo: TeacherPaperRepository,
    storage: StorageBackend,
    gemini_client: GeminiClient,
    job: MeteredJob,
    retry_token: datetime,
) -> None:
    """Read one batch paper's cover again and store the match. Never raises.

    Runs on :data:`_grading_pool`. A failure is recorded on the paper as ``read_failed``
    again, and logged by exception type only (``cover_link.fail_cover_read``).

    ``job`` is the ``mark_paper`` hold the request reserved (owner decision 33). Its cost
    scope opens here, on the pool thread, which does not inherit the request's context:
    ``with job.run():`` encloses the paid read, so it settles at the retry's actual cost, and
    a failure inside it (or a paper deleted meanwhile) releases the hold, charged nothing.
    ``job.run()`` raises :class:`UsageBlocked` or :class:`UsageUnavailable` on entry when the
    hold expired while the job queued and cannot be restarted; no model call has been made
    then, and the read is recorded as failed so the teacher can retry.
    """
    token = current_run_id.set(f"teacher:{paper_id}")
    try:
        with job.run():
            row = repo.get(paper_id)
            if row is None:
                job.abandon()
                return
            if row.cover_read_started_at != retry_token:
                # Superseded while it queued (the grading run stored the read, the teacher chose
                # a student, or a newer retry took over): its writes would be refused, so it must
                # not pay for the call either.
                job.abandon()
                return
            with tempfile.TemporaryDirectory() as tmp:
                scan_path = _download_to(
                    storage,
                    settings.storage.bucket,
                    row.storage_path,
                    Path(tmp) / Path(row.storage_path).name,
                )
                with script_cost_scope(settings, script_key=f"teacher_paper:{paper_id}"):
                    if not _detection_available(settings):
                        record_unread(paper_id, repo, retry_token=retry_token)
                    else:
                        read_and_match(
                            paper_id,
                            scan_path,
                            repo=repo,
                            extractor=ScanMetadataExtractor(gemini_client),
                            known=row.metadata,
                            retry_token=retry_token,
                        )
    except Exception as exc:
        fail_cover_read(paper_id, repo, exc, retry_token=retry_token)
    finally:
        current_run_id.reset(token)


def _lifecycle(
    row: TeacherPaperRow, kind: PaperKind, *, open_reviews: int, batch_released: bool
) -> PaperLifecycle:
    """Where a paper is on its way to the student.

    A finished review is not "needs review": a graded paper with no open review item waits
    for its batch to be released. Released wins once the batch is released or a released
    attempt exists.
    """
    if kind == "failed":
        return "failed"
    if kind in ("processing", "queued"):
        return "processing"
    if batch_released or row.result_attempt_id is not None:
        return "released"
    return "review" if open_reviews > 0 else "waiting"


def _paper_summary(
    row: TeacherPaperRow,
    viewer_id: uuid.UUID,
    *,
    open_reviews: int = 0,
    open_review_questions: int = 0,
    review_item_id: uuid.UUID | None = None,
    batch_released: bool = False,
    roster: Mapping[uuid.UUID, RosterStudent] | None = None,
) -> PaperSummaryDTO:
    """Build the grid-card DTO for one stored paper.

    ``canDelete`` mirrors the uploader-only rule ``DELETE /papers/{id}``
    enforces, so it can never disagree with what that route actually allows.
    """
    kind = _row_kind(row)
    can_delete = row.uploaded_by == viewer_id
    report = row.report if kind in ("graded", "review") else None
    lifecycle = _lifecycle(row, kind, open_reviews=open_reviews, batch_released=batch_released)
    link = effective_link(row, roster or {}) if row.uploaded_by == viewer_id else None
    shared = {
        "lifecycle": lifecycle,
        "openReviewCount": open_reviews,
        "openReviewQuestionCount": open_review_questions,
        "reviewItemId": None if review_item_id is None else str(review_item_id),
        "batchId": None if row.batch_id is None else str(row.batch_id),
        "link": None
        if link is None
        else PaperLinkDTO(
            state=link.state,
            studentId=None if link.student is None else link.student.studentId,
            studentName=None if link.student is None else link.student.displayName,
        ),
        "stage": row.stage,
        "progress": None
        if row.progress is None
        else PaperProgressDTO(done=row.progress[0], total=row.progress[1]),
        "uploadedAt": row.created_at,
        "attemptId": str(row.result_attempt_id)
        if lifecycle == "released" and row.result_attempt_id is not None
        else None,
    }
    if report is None:
        return PaperSummaryDTO(
            id=str(row.id),
            name=_paper_label(row),
            kind=kind,
            status="Failed" if kind == "failed" else kind.capitalize(),
            error=_row_error(row),
            canDelete=can_delete,
            **shared,
        )
    correction = report.correction
    # Finding E (US-039 consumer-fixes brief): the minimum must be over
    # questions a marker actually scored, not every question. A genuine
    # US-039 blank carries `confidence_score == 0.0` with
    # `needs_teacher_review == False`, so an unfiltered `min` renders a
    # ten-question "Graded" paper with one blank as "Graded · 0.00". Using
    # `marker_scored` here rather than `review_reasons_for` (as
    # `_graded_pipeline_steps` does for Finding F) because this population is
    # "was this question scored at all", not "does it need review" -- a
    # genuinely low-confidence *scored* question must still pull the minimum
    # down.
    scored = [q for q in correction.questions if marker_scored(q.marker_source)]
    min_conf = min(
        (q.confidence_score for q in scored),
        default=1.0,
    )
    return PaperSummaryDTO(
        id=str(row.id),
        name=_paper_label(row),
        kind=kind,
        status="Review" if kind == "review" else "Graded",
        awardedMarks=correction.awarded_marks,
        maxMarks=correction.maximum_marks,
        confidence=round(min_conf, 2),
        needsReview=open_reviews > 0,
        canDelete=can_delete,
        **shared,
    )


def _batch_tabs(summaries: list[PaperSummaryDTO]) -> list[BatchTabDTO]:
    """Live tab counts. A failed paper shows under All only."""

    def count(lifecycle: str) -> str:
        return str(sum(1 for p in summaries if p.lifecycle == lifecycle))

    return [
        BatchTabDTO(id="all", label="All", count=str(len(summaries))),
        BatchTabDTO(id="processing", label="Marking", count=count("processing")),
        BatchTabDTO(id="review", label="Needs review", count=count("review")),
        BatchTabDTO(id="waiting", label="Waiting to release", count=count("waiting")),
        BatchTabDTO(id="released", label="Released", count=count("released")),
    ]


@router.get("/papers", response_model=PaperListDTO)
def list_papers(
    actor: Annotated[TeamActor, Depends(_TEAM_VIEW)],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
) -> PaperListDTO:
    """Return every paper visible to the caller (DS11) as grid cards plus batch tabs."""
    auth = actor.auth
    viewer_id, viewer_role = _viewer(auth)
    rows = repo.list_visible(viewer_id=viewer_id, viewer_role=viewer_role)
    paper_ids = [r.id for r in rows]
    open_reviews = repo.open_review_counts(paper_ids)
    open_review_questions = repo.open_review_question_counts(paper_ids)
    first_items = repo.oldest_open_review_item_ids(paper_ids)
    released = repo.released_batch_ids({r.batch_id for r in rows if r.batch_id is not None})
    mine = any(r.uploaded_by == viewer_id and r.student_id is not None for r in rows)
    roster = {s.student_id: s for s in repo.roster_with_classes(viewer_id)} if mine else {}
    papers = [
        _paper_summary(
            r,
            viewer_id,
            open_reviews=open_reviews.get(r.id, 0),
            open_review_questions=open_review_questions.get(r.id, 0),
            review_item_id=first_items.get(r.id),
            batch_released=r.batch_id in released,
            roster=roster,
        )
        for r in rows
    ]
    return PaperListDTO(papers=papers, tabs=_batch_tabs(papers))


@router.post("/papers/{paper_id}/regrade", status_code=202)
def regrade_paper(
    paper_id: str,
    actor: Annotated[TeamActor, Depends(_TEAM_REGRADE)],
    settings: Annotated[Settings, Depends(get_settings)],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
    gemini_client: Annotated[GeminiClient, Depends(get_gemini_client)],
    corpus: Annotated[SchemeCorpusRepository, Depends(get_scheme_corpus_repo)],
    catalogue: Annotated[CatalogueService, Depends(get_catalogue_service)],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
) -> dict[str, str]:
    """Queue a paper for (re-)grading and return immediately.

    The fire-and-forget sibling of the old ``POST /grade`` stream, which DS14
    deletes along with ``POST /extract``: same work, no stream, and now the
    run is claimed with one conditional ``UPDATE`` (spec §4.2) rather than a
    process-local ``Future``, so a teacher leaning on Retry — or two Cloud Run
    instances answering the same click — cannot double-mark the same scan or
    double-charge the Gemini budget for it. ``202`` regardless of whether this
    call won the claim: either way the row is (or already was) in flight, and
    the console keeps polling for the outcome.

    Metered as ``regrade`` (billing spec §5.7): the hold is taken before the
    claim, so a 402 never claims the run, and a lost claim releases it. An
    assistant regrading for the lead draws on the lead's chain (R4).
    """
    auth = actor.auth
    row = _require_paper(repo, auth, paper_id)
    # Retired subjects are read-only, and that covers re-marking. Before any hold is taken.
    for identity in _stored_identities(row):
        reason = _identity_refusal(
            catalogue,
            identity,
            judge_window=identity is row.metadata,
            own_scheme=row.scheme_storage_path is not None,
        )
        if reason is not None:
            raise HTTPException(status_code=409, detail=reason)
    job = meter.reserve(meter.authorize(request_from_team(actor, MeteredAction.REGRADE)))
    try:
        _start_run_if_claimed(
            row.id,
            settings,
            repo,
            storage,
            history_store,
            gemini_client,
            corpus,
            catalogue=catalogue,
            job=job,
        )
    except BaseException:
        job.release()
        raise
    return {"paperId": paper_id, "status": "processing"}


def _deleted_teacher_paper_dto(row: DeletedTeacherPaper) -> DeletedTeacherPaperDTO:
    return DeletedTeacherPaperDTO(
        paperId=str(row.paper_id),
        label=row.label,
        deletedAt=row.deleted_at,
        restoreDeadline=row.restore_deadline,
    )


def _raise_for_deletion(exc: PaperDeletionError) -> NoReturn:
    """Map a console delete/restore error to its status (R2, mirrors ``student_deletion``).

    The 404 body is fixed at ``"No such paper"`` for not-yours and not-found
    alike, so a foreign teacher's paper answers exactly as an unknown one
    would — the same non-leak rule Task 8's student routes follow. There is
    no D8 hold here. :class:`PaperNotRestorableError` (the retention window
    has closed) is a 410. :class:`PaperRestoreConflictError` (another paper in
    the batch has taken the student) falls to the final 409.
    """
    if isinstance(exc, PaperNotFoundError):
        raise HTTPException(status_code=404, detail="No such paper") from exc
    if isinstance(exc, PaperNotRestorableError):
        raise HTTPException(status_code=410, detail=str(exc)) from exc
    # Live: a restore blocked by `PaperRestoreConflictError` lands here. It also
    # keeps this function total over `PaperDeletionError` if a subclass is added.
    raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/papers/deleted", response_model=DeletedTeacherPapersDTO)
def list_deleted_papers(
    actor: Annotated[TeamActor, Depends(_TEAM_VIEW)],
    service: Annotated[TeacherPaperDeletionService, Depends(get_teacher_paper_deletion_service)],
) -> DeletedTeacherPapersDTO:
    """The caller's still-restorable console deletions (R2, review amendment R7-R10).

    Declared ahead of ``GET /papers/{paper_id}`` in this module so the
    literal segment ``deleted`` can never be captured as a ``paper_id`` by
    that route — the same ordering concern Task 8's
    ``GET /student/attempts/deleted`` documents for its own router.
    """
    auth = actor.auth
    rows = service.list_deleted(auth.user_id)
    return DeletedTeacherPapersDTO(
        papers=[_deleted_teacher_paper_dto(r) for r in rows], retentionDays=RETENTION_DAYS
    )


@router.delete("/papers/{paper_id}", status_code=204)
def delete_paper(
    paper_id: str,
    actor: Annotated[TeamActor, Depends(_TEAM_MANAGE_CLASSES)],
    service: Annotated[TeacherPaperDeletionService, Depends(get_teacher_paper_deletion_service)],
) -> Response:
    """Soft-delete this teacher's own console paper and withdraw its open review items (R2).

    204 on success. Only the uploader may delete their own paper — another
    teacher's, or a school admin looking at it, gets the same fixed 404 as an
    unknown id (:meth:`TeacherPaperDeletionService.delete`'s own docstring).
    A run still in flight is stopped, not merely hidden.
    """
    auth = actor.auth
    try:
        service.delete(auth.user_id, paper_id)
    except PaperDeletionError as exc:
        _raise_for_deletion(exc)
    return Response(status_code=204)


@router.post("/papers/{paper_id}/restore", status_code=204)
def restore_paper(
    paper_id: str,
    actor: Annotated[TeamActor, Depends(_TEAM_MANAGE_CLASSES)],
    service: Annotated[TeacherPaperDeletionService, Depends(get_teacher_paper_deletion_service)],
) -> Response:
    """Undo the deletion of this teacher's own console paper within the retention window (R2).

    204 on success. 404 if the id is not the caller's own or was never
    deleted; 410 once the restore window has closed.
    """
    auth = actor.auth
    try:
        service.restore(auth.user_id, paper_id)
    except PaperDeletionError as exc:
        _raise_for_deletion(exc)
    return Response(status_code=204)


@router.get("/papers/{paper_id}", response_model=PaperDetailDTO)
def get_paper(
    paper_id: str,
    actor: Annotated[TeamActor, Depends(_TEAM_VIEW)],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
) -> PaperDetailDTO:
    """Return the grade detail (questions, weak areas, pipeline) for a visible paper.

    Served for papers still being graded too, with a live pipeline and no
    marks — a page reload mid-run has something to render either way (D6.13).
    An unknown *or invisible* id is a 404 (DS11): this never reveals whether a
    paper exists to a caller who may not see it.
    """
    auth = actor.auth
    row = _require_paper(repo, auth, paper_id)
    kind = _row_kind(row)
    report = row.report if kind in ("graded", "review") else None
    if report is None:
        return PaperDetailDTO(
            id=str(row.id),
            name=_paper_label(row),
            kind=kind,
            error=_row_error(row),
            metadata=_detected_fields(row.metadata) if row.metadata else [],
            pipeline=_live_pipeline_steps(row),
        )
    correction = report.correction
    return PaperDetailDTO(
        id=str(row.id),
        name=_paper_label(row),
        kind=kind,
        awardedMarks=correction.awarded_marks,
        maxMarks=correction.maximum_marks,
        needsReview=correction.needs_teacher_review,
        metadata=_detected_fields(correction.metadata),
        pipeline=_graded_pipeline_steps(report),
        questions=[question_to_dto(q) for q in correction.questions],
        weakAreas=[weak_area_to_dto(w) for w in report.weaknesses.weak_areas],
    )


@router.get(
    "/papers/{paper_id}/preview",
    responses={200: {"content": {"image/png": {}}, "description": "Page 1 of the scan"}},
)
def get_paper_preview(
    paper_id: str,
    request: Request,
    actor: Annotated[TeamActor, Depends(_TEAM_VIEW)],
    settings: Annotated[Settings, Depends(get_settings)],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
) -> Response:
    """Render page 1 of a paper's stored scan as a PNG thumbnail.

    Rendered server-side rather than handing the browser the raw file: the card
    thumbnail is a 64px strip, and an ``<embed>``-ed scan there would pull a
    multi-megabyte download and a viewer chrome into every card in the grid. It
    also keeps the scan itself behind the router's staff guard and DS11
    visibility — the response is an image of one page, not the document.

    A ``def`` route, not ``async def``: FastAPI already runs a synchronous
    handler in its own worker thread, so the blocking ``storage.download``
    below does not need an explicit ``anyio.to_thread`` wrap the way the
    upload routes' calls do from inside ``async def``.

    Caching (owner decision S2, #249): ``Cache-Control: private, no-cache``
    with an ``ETag`` (:func:`preview_etag`), so the browser keeps the
    thumbnail but asks again on every view. The checks run in this order:

    1. ``_require_paper``: the DB row and the visibility rule. A paper the
       caller may not see is the same 404 whatever ``If-None-Match`` says, so
       a tag never stands in for authorisation. The row is also the
       existence check a ``304`` relies on: a paper with no row never reaches
       the tag.
    2. The tag, from the row alone.
    3. ``If-None-Match`` naming it (:func:`etag_matches`): a ``304``, with no
       download and no render.
    4. Otherwise the download (404 when the object has expired or was never
       written, DS9: a stored scan is not forever, and a caller sees that as
       "no scan", not a crash), the render, and a ``200``.

    A consequence of answering a ``304`` from the row: a browser that cached
    the thumbnail of a paper whose stored object has since expired keeps
    seeing it until the row goes. The row is what authorises the view, and
    the object's expiry does not change who may see the paper; the first
    request without the tag after expiry gets the 404.

    Image uploads (the console accepts images as well as PDFs) are decoded
    by Pillow exactly as the marker and the crop decode them (orientation,
    wide grey, transparency), and PDFs are drawn by PyMuPDF; the bytes
    decide which (:func:`~lemely.io.scan_render.render_preview_png`).

    The render runs in :data:`~lemely.runtime.sandbox.INTERACTIVE_WORKER`, a
    memory-limited child that is killed past ``preview_timeout_seconds``
    (#260): a scan's refusal crosses back with its own message (422); a
    render that fails there is a 422 with a fixed message, and no worker to
    render in is a 503 (``sandbox_failure_to_http``). A render that fails in
    process (the sandbox disabled) gets the same fixed message: the
    exception's text goes to the ``paper_preview_failed`` log line only.
    """
    auth = actor.auth
    row = _require_paper(repo, auth, paper_id)
    etag = preview_etag(row)
    caching = {"ETag": etag, "Cache-Control": _PREVIEW_CACHE_CONTROL}
    # Every line of the header: a list header sent as several lines is one
    # list (RFC 9110 section 5.3), and the matching tag may be on any of them.
    if_none_match = ", ".join(request.headers.getlist("if-none-match")) or None
    if etag_matches(if_none_match, etag):
        return Response(status_code=304, headers=caching)

    try:
        data = storage.download(settings.storage.bucket, row.storage_path)
    except StorageObjectNotFoundError:
        raise HTTPException(
            status_code=404, detail=f"No stored scan for paper {paper_id}"
        ) from None

    try:
        png = sandbox.INTERACTIVE_WORKER.call(
            PREVIEW_TARGET,
            data,
            timeout=sandbox.sandbox_settings().preview_timeout_seconds,
            result_type=bytes,
        )
    except RenderRefused as exc:
        # The refusal's message is the user's; its reason and numbers go to
        # the log, as the crop logs its refusals (final review R1, minor 7).
        log.warning("paper_preview_refused", paper_id=paper_id, reason=exc.reason, **exc.fields)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ScanRejectedError as exc:
        log.warning("paper_preview_rejected", paper_id=paper_id, reason=exc.reason, detail=str(exc))
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except sandbox.SandboxFailure as exc:
        raise sandbox_failure_to_http(exc, event="paper_preview_failed", paper_id=paper_id) from exc
    except Exception as exc:
        # The in-process path: with the sandbox disabled the render runs in
        # this process and its own exceptions arrive here unchanged (from the
        # worker, only a ``LemelyError`` other than the two above could). A
        # scan that cannot be rendered is not a server fault — it is a file
        # the teacher uploaded that is not the document type it claimed to be.
        # Its text (a library's message, a path) stays in the log; the client
        # gets the fixed message (#249).
        log.warning("paper_preview_failed", paper_id=paper_id, error=str(exc))
        raise HTTPException(status_code=422, detail=SANDBOX_FAILED_DETAIL) from exc

    return Response(content=png, media_type="image/png", headers=caching)


@router.get("/grading/queue", response_model=GradingQueueDTO)
def grading_queue(
    actor: Annotated[TeamActor, Depends(_TEAM_VIEW)],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
) -> GradingQueueDTO:
    """Return low-confidence questions flagged for teacher review across visible papers.

    Membership uses :func:`~lemely.db.review_queue_rules.review_reasons_for` --
    the *same* predicate that decides whether a ``ReviewQueueItem`` row gets
    written for this question (``AttemptRepository.persist_correction``,
    ``TeacherPaperRepository._review_items_for``) -- rather than
    re-deriving ``needs_teacher_review or confidence_score < _REVIEW_CONFIDENCE``
    inline. This route does not read ``ReviewQueueItem`` at all (it
    recomputes straight from ``report_json``), which is exactly how it
    diverged from both repos: before this fix, a genuine US-039 blank
    (``confidence_score == 0.0``) sorted to the very top of this
    ascending-by-confidence list, so a paper with several unattempted parts
    put every one of them as the first rows a teacher sees here -- the
    product-owner-rejected outcome, on the most visible surface, with no
    ``ReviewQueueItem`` row involved.
    """
    auth = actor.auth
    viewer_id, viewer_role = _viewer(auth)
    rows: list[QueueRowDTO] = []
    for row in repo.list_visible(viewer_id=viewer_id, viewer_role=viewer_role):
        report = row.report
        if report is None:
            continue
        for question in report.correction.questions:
            if next(review_reasons_for(question), None) is None:
                continue
            rows.append(
                QueueRowDTO(
                    paperId=str(row.id),
                    # A paper's `student_id` is set only by a cover match or the
                    # teacher's own choice, and only for a batch paper, so a
                    # queue row is still named for its paper, same as the grid.
                    name=_paper_label(row),
                    questionId=question.question_id,
                    topic=question.topic,
                    confidence=round(question.confidence_score, 2),
                    awardedMarks=question.awarded_marks,
                    maxMarks=question.maximum_marks,
                )
            )
    rows.sort(key=lambda r: r.confidence if r.confidence is not None else 1.0)
    return GradingQueueDTO(rows=rows)


# ---------------------------------------------------------------------------
# Mark schemes.
# ---------------------------------------------------------------------------


def _scheme_row_dto(row: SchemeCorpusRow) -> SchemeRowDTO:
    """Build a :class:`SchemeRowDTO` from a corpus row (spec §4.3)."""
    return SchemeRowDTO(
        doc=row.doc,
        paper=f"Paper {row.paper_number} V{row.paper_variant}",
        session=_session_label(SESSION_MONTH_LABELS[row.session_month], row.session_year),
        maxMarks=row.maximum_mark,
        questionCount=row.question_count,
        status="parsed",
    )


@router.get("/schemes", response_model=SchemeListDTO)
def list_schemes(
    corpus: Annotated[SchemeCorpusRepository, Depends(get_scheme_corpus_repo)],
) -> SchemeListDTO:
    """Return parsed mark schemes from the corpus plus computed stats (spec §4.3).

    The "Failed" stat card — which used to count unreadable JSON files on
    disk — is gone: a row here is a ``mark_schemes`` record, and nothing on
    disk can fail to load any more.
    """
    rows = corpus.list_rows()
    return SchemeListDTO(
        schemes=[_scheme_row_dto(r) for r in rows],
        stats=[StatCardDTO(key="Parsed", value=str(len(rows)), unit="schemes")],
    )


@router.post("/schemes", response_model=SchemeRowDTO)
async def upload_scheme(
    settings: Annotated[Settings, Depends(get_settings)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
    corpus: Annotated[SchemeCorpusRepository, Depends(get_scheme_corpus_repo)],
    scheme_pdf: Annotated[UploadFile, File()],
) -> SchemeRowDTO:
    """Parse an uploaded CAIE mark-scheme PDF deterministically and persist it (spec §4.3).

    Uses :class:`DeterministicMarkSchemeParser` (no Gemini call). On success the
    parsed scheme replaces the ``mark_schemes`` row for its paper (``store`` is
    insert-or-replace, keyed on paper identity) and the PDF itself lands in
    object storage at ``schemes/{mark_scheme_id}/{safe_name}`` (spec §4.1).
    A subject with no bundled syllabus taxonomy is a 422 — see
    :meth:`SchemeCorpusRepository.store`.

    The parse runs in :data:`~lemely.runtime.sandbox.EXTRACTION_WORKER`
    (:func:`~lemely.io.scheme_parse.parse_scheme_in_worker`, #260), off the
    event loop, within ``scheme_parse_timeout_seconds``: pdfplumber inflates
    whatever a PDF's content streams hold, and a 204 KB upload took the web
    process 416 MiB (final review R3, I3). A scheme that cannot be read —
    the parser's refusal, a file it cannot open, a worker that ran out of
    memory or time — is a 422 with the fixed
    :data:`~lemely.io.scheme_parse.SCHEME_READ_FAILED_MESSAGE`; no worker to
    parse in (busy past the timeout behind a scan extraction, or none could
    start) is a 503. Why it failed goes to the ``scheme_parse_failed`` log
    line only.

    A re-upload for a paper identity already in the corpus reuses that paper's
    ``mark_scheme_id`` (``store`` is insert-or-replace), so the *object key*
    can collide with — or, on a different client filename, silently orphan —
    whatever this scheme's PDF was uploaded as last time. The previous key,
    if any, is deleted before the new one is written: on a same-filename
    re-upload this is what makes the new ``storage.upload`` succeed at all
    against a create-only backend (spec §4.1); on a different-filename
    re-upload it is what stops the old object being orphaned forever.
    """
    pdf_bytes = await scheme_pdf.read()
    check_upload_cap(pdf_bytes, max_bytes=_MAX_UPLOAD_BYTES, content_type=scheme_pdf.content_type)
    # Sanitise the client filename to a basename — the raw value must never be
    # trusted as a path (traversal into ``../`` etc.). The parser reads the
    # paper's identity from it, so the worker parses the file under this name.
    filename = _safe_upload_name(scheme_pdf.filename, "scheme.pdf")
    try:
        scheme = await anyio.to_thread.run_sync(
            functools.partial(
                parse_scheme_in_worker,
                pdf_bytes,
                filename,
                settings.det_parser,
                timeout=sandbox.sandbox_settings().scheme_parse_timeout_seconds,
            )
        )
    except sandbox.SandboxFailure as exc:
        raise sandbox_failure_to_http(
            exc,
            event="scheme_parse_failed",
            failed_detail=SCHEME_READ_FAILED_MESSAGE,
            unavailable_detail=SCHEME_PARSE_UNAVAILABLE_DETAIL,
            content_type=scheme_pdf.content_type,
            byte_size=len(pdf_bytes),
        ) from exc
    except Exception as exc:
        # The parser's refusal (a ``ParseError``, which crosses the worker
        # intact), or, with the sandbox disabled, whatever pdfplumber raised in
        # this process. Its text names the file and the parser's internals: the
        # log keeps it, the client gets the fixed message.
        log.warning(
            "scheme_parse_failed",
            reason="parse",
            error=str(exc),
            error_type=type(exc).__name__,
            content_type=scheme_pdf.content_type,
            byte_size=len(pdf_bytes),
        )
        raise HTTPException(status_code=422, detail=SCHEME_READ_FAILED_MESSAGE) from exc

    scheme_id = corpus.store(scheme, provenance="teacher_upload:deterministic")
    if scheme_id is None:
        raise HTTPException(
            status_code=422,
            detail=(
                f"No bundled syllabus for subject {scheme.metadata.subject_code}; "
                "cannot file this scheme."
            ),
        )
    # `corpus.store` above has already committed the new parsed payload under
    # `scheme_id` — the database is authoritative from this point on. A
    # failure in either storage call below must not look like a silent
    # success, and `set_source_document` (which would make the row claim the
    # new key holds this content) must not run unless the upload actually
    # landed it.
    key = f"schemes/{scheme_id}/{filename}"
    previous_key = corpus.get_source_document(scheme_id)
    try:
        if previous_key is not None:
            storage.delete(settings.storage.bucket, previous_key)
        storage.upload(settings.storage.bucket, key, pdf_bytes, scheme_pdf.content_type)
    except Exception as exc:
        # The backend's text can name the bucket and the object key: log it,
        # tell the client only that storing failed.
        log.warning("scheme_pdf_store_failed", error=str(exc), error_type=type(exc).__name__)
        raise HTTPException(status_code=503, detail=_SCHEME_STORE_FAILED_DETAIL) from exc
    corpus.set_source_document(scheme_id, key)
    return _scheme_row_dto(next(r for r in corpus.list_rows() if r.id == scheme_id))


# ---------------------------------------------------------------------------
# AI quizzes.
# ---------------------------------------------------------------------------


def _existing_questions(
    bank_service: QuestionBankService,
    caller_id: uuid.UUID,
    school_ids: Sequence[uuid.UUID],
    subject_code: str,
) -> list[GeneratedQuestion]:
    """Load the caller's reusable generated-question pool from the question bank.

    Reads the bank behind ``visible_bank_filter`` — platform-shared rows, the
    caller's own, and their school's — rather than the old
    ``output_dir/questions/*.json`` scan. Two reasons, both load-bearing:

    * That scan was the same process-global tenancy leak ``/quizzes/pools``
      was moved off (``docs/quiz-model.md`` §1.3): it fed *every* teacher's
      generated questions into *every* other teacher's quiz.
    * Since chunk D, ``/quizzes/generate`` persists to the bank instead of
      writing those JSON files, so nothing writes that directory any more.
      Left on disk this would have been a reuse path that silently always
      returned nothing — every preview re-generating from scratch against
      the Gemini budget, and the no-key degraded path returning an empty
      quiz forever, with a docstring still claiming a working pool.

    Only ``generated`` rows are reused: ``past_paper`` and ``teacher_upload``
    rows are not this builder's material, and blending them here would let a
    band-less ad-hoc generation quietly serve up past-paper content.
    """
    rows: list[QuestionBankRow] = []
    for band in ("foundation", "standard", "challenge"):
        rows.extend(
            bank_service.select_questions(
                caller_id,
                school_ids,
                subject_code=subject_code,
                band=band,
                count=_REUSE_POOL_PER_BAND,
                source=QuestionSource.generated,
            )
        )
    return [
        GeneratedQuestion(
            topic=row.topic or "",
            difficulty=row.difficulty,
            prompt=row.prompt,
            model_answer=row.model_answer or "",
            mark_scheme_points=list(row.mark_scheme_points),
            total_marks=row.total_marks,
            source_question_ids=list(row.source_question_ids),
        )
        for row in rows
    ]


@router.get("/quizzes/pools", response_model=QuizPoolsDTO)
def quiz_pools(
    actor: Annotated[TeamActor, Depends(_TEAM_QUIZ)],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
    class_service: Annotated[ClassService, Depends(get_class_service)],
    bank_service: Annotated[QuestionBankService, Depends(get_question_bank_service)],
    subject_code: str = "",
) -> QuizPoolsDTO:
    """Return the quiz question-source pools with live counts, from the bank.

    Moved off the process-global ``output_dir/questions`` disk scan onto
    :class:`QuestionBankService` behind ``visible_bank_filter``
    (``docs/quiz-model.md`` §2/§1.3): the previous scan read every teacher's
    generated questions indiscriminately (a tenancy leak); this reads only
    what is platform-shared, the caller's own, or their school's. ``past`` is
    genuinely ``0`` for a subject with no indexed past-paper rows (D3.7) —
    ``detail`` then carries the exact honest-degradation wording rather than
    a plausible-looking zero with no explanation. ``ai`` is now real data
    too: ``POST /quizzes/generate`` (below) is the only path that ever fills
    it (D3.7's "the bank ships empty" consequence).
    """
    # The guard has already parsed the token subject (401 otherwise), so this is the
    # acting teacher's id as a UUID: the caller's own, or the lead's for an assistant.
    caller_uuid = actor.lead_teacher_user_id
    resolved_subject = subject_code or _infer_subject_code(history_store) or "0000"
    school_ids = class_service.member_school_ids(caller_uuid)

    def _pool_total(source: QuestionSource) -> int:
        counts = bank_service.count_by_band(
            caller_uuid, school_ids, subject_code=resolved_subject, source=source
        )
        return sum(counts.values())

    past = _pool_total(QuestionSource.past_paper)
    ai = _pool_total(QuestionSource.generated)
    mine = _pool_total(QuestionSource.teacher_upload)

    past_detail = (
        f"No past-paper questions indexed for {resolved_subject} yet; use generated questions."
        if past == 0
        else "CAIE official, from parsed papers"
    )
    return QuizPoolsDTO(
        pools=[
            QuestionPoolDTO(key="past", label="Past papers", detail=past_detail, count=past),
            QuestionPoolDTO(
                key="ai",
                label="AI-generated",
                detail="Stylistically matched to CAIE",
                count=ai,
            ),
            QuestionPoolDTO(
                key="mine",
                label="My uploads",
                detail="Your uploaded questions",
                count=mine,
            ),
        ]
    )


@router.get("/quizzes/topics", response_model=QuizTopicsDTO)
def quiz_topics(
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
) -> QuizTopicsDTO:
    """Return candidate quiz topics ranked by aggregate marks lost across history.

    Topics come from the aggregate :class:`WeaknessReport` folded over every
    student's history. ``selected`` is always ``False`` — pre-selection is UI
    state, not backend data.
    """
    aggregate = _aggregate_history_weaknesses(history_store)
    topics = [
        QuizTopicDTO(
            topic=area.topic,
            marksLost=area.lost_marks,
            marksAvailable=area.maximum_marks,
        )
        for area in aggregate.weak_areas
    ]
    return QuizTopicsDTO(topics=topics)


def _aggregate_history_weaknesses(history_store: HistoryStoreProtocol) -> WeaknessReport:
    """Fold every student's history into one aggregate :class:`WeaknessReport`."""
    all_records: list[PaperRecord] = []
    for student_id in history_store.list_students():
        all_records.extend(history_store.load(student_id).records)
    combined = StudentHistory(student_id="__all__", records=all_records)
    return aggregate_weaknesses_from_history(combined)


def _preview_question(question: GeneratedQuestion) -> PreviewQuestionDTO:
    """Convert a core :class:`GeneratedQuestion` into a preview DTO."""
    return PreviewQuestionDTO(
        topic=question.topic,
        difficulty=question.difficulty,
        prompt=question.prompt,
        marks=question.total_marks,
        source="existing" if question.source_question_ids else "ai",
        sourceQuestionIds=list(question.source_question_ids),
    )


def _build_quiz(
    settings: Settings,
    history_store: HistoryStoreProtocol,
    gemini_client: GeminiClient,
    bank_service: QuestionBankService,
    caller_id: uuid.UUID,
    school_ids: Sequence[uuid.UUID],
    *,
    subject_code: str,
    count: int,
    topics: list[str] | None,
) -> tuple[GeneratedQuiz, set[str]]:
    """Assemble a quiz via :class:`TeacherQuizBuilder` (select-then-generate).

    Generation is only attempted when an API key is configured (mirroring
    :func:`upload_paper`); without one the quiz is built from the existing
    question pool alone so the endpoint degrades to a partial result instead of
    raising an unhandled 500 on the default no-key state. A runtime generation
    failure is surfaced as a clean 503, never a 500.

    The reuse pool comes from the question bank scoped to ``caller_id``/
    ``school_ids`` (see :func:`_existing_questions`), so one teacher's
    generated questions never reach another's quiz.

    Returns the quiz **and the prompts that came from the reuse pool**. The
    caller needs the second element to avoid writing a reused question back
    into the bank it was just read from: now that reuse reads the bank
    rather than a directory nothing writes, an unfiltered write-back would
    duplicate every reused question on every generate, inflating the live
    pool count — the exact failure ``uq_question_bank_paper_question`` exists
    to prevent on the past-paper side (§1.3), which generated rows (no
    ``paper_id``) are not covered by.
    """
    aggregate = _aggregate_history_weaknesses(history_store)
    resolved_subject = subject_code or _infer_subject_code(history_store) or "0000"
    existing = _existing_questions(bank_service, caller_id, school_ids, resolved_subject)
    reused_prompts = {q.prompt for q in existing}

    if not llm_key_configured(settings, "generation"):
        # No generation possible: return whatever the existing pool can supply.
        builder = TeacherQuizBuilder(
            QuestionGenerator(gemini_client),
            existing_questions=existing,
        )
        return (
            builder.build(
                resolved_subject,
                WeaknessReport(weak_areas=[]),  # empty → builder skips generation
                count=count,
                topics=topics,
            ),
            reused_prompts,
        )

    builder = TeacherQuizBuilder(
        QuestionGenerator(gemini_client),
        existing_questions=existing,
    )
    try:
        return (
            builder.build(
                resolved_subject,
                aggregate,
                count=count,
                topics=topics,
            ),
            reused_prompts,
        )
    except Exception as exc:  # generation failed at runtime — degrade cleanly.
        raise HTTPException(
            status_code=503,
            detail=f"Quiz generation is temporarily unavailable: {exc}",
        ) from exc


def _infer_subject_code(history_store: HistoryStoreProtocol) -> str | None:
    """Infer a subject code from the most recent recorded paper, if any."""
    records = _latest_records(history_store)
    if not records:
        return None
    return records[-1].metadata.subject_code


def _quiz_to_preview(quiz: GeneratedQuiz) -> QuizPreviewDTO:
    """Convert a :class:`GeneratedQuiz` into the preview response (2.5 min/question)."""
    questions = [_preview_question(q) for q in quiz.questions]
    return QuizPreviewDTO(
        subjectCode=quiz.subject_code,
        questions=questions,
        estMinutes=round(len(questions) * 2.5),
    )


#: ``count`` on the preview and generate routes: the size of a billed generation request.
#: Bounded on the wire at the meter's own estimate clamp, so the hold always covers the work
#: and an out-of-range count is a 422 from schema validation, before any ledger read.
_QuizCount = Annotated[int, Query(ge=1, le=MAX_ESTIMATE_INPUTS)]


def _preview_quiz_target(count: _QuizCount = 4) -> UsageTarget:
    """``POST /quizzes/preview``'s estimate input: the questions requested (same default).

    Reads no record, so it needs no meter read. ``subject_code`` is deliberately ``None``:
    the route's ``subject_code`` query is client input, and a teacher chain has no seat to
    route by subject.
    """
    return UsageTarget(subject_code=None, input_count=count)


def _generate_quiz_target(count: _QuizCount = 5) -> UsageTarget:
    """``POST /quizzes/generate``'s estimate input: the questions requested (same default)."""
    return UsageTarget(subject_code=None, input_count=count)


def _build_quiz_metered(
    meter: UsageMeter,
    usage: UsageGrantContext,
    settings: Settings,
    history_store: HistoryStoreProtocol,
    gemini_client: GeminiClient,
    bank_service: QuestionBankService,
    caller_id: uuid.UUID,
    school_ids: Sequence[uuid.UUID],
    *,
    subject_code: str,
    count: int,
    topics: list[str] | None,
    persist: Callable[[GeneratedQuiz, set[str]], None] | None = None,
    catalogue: CatalogueService,
) -> tuple[GeneratedQuiz, set[str]]:
    """Run :func:`_build_quiz` as the metered job the route reserved the hold for.

    The route is a synchronous ``def``, so FastAPI runs it in one worker thread and
    ``meter.job`` reserves, runs and settles in that thread (never nested). The 402 for a
    balance that is gone, or a hold that cannot be renewed (:class:`UsageBlocked`), is
    raised before any model call. An exception (the clean 503 included) releases the hold.
    A quiz with no question is work that failed without raising: it is abandoned, so a
    paid-for nothing charges 0 (billing spec §2.4).

    ``persist`` (the generate route's bank write) runs inside the job, on a non-empty quiz,
    before the settle: a write that fails releases the hold, so a 500 never bills.
    """
    # Retired subjects get no new quiz: refused before the hold, whether the subject
    # was asked for or inferred from history.
    resolved_subject = subject_code or _infer_subject_code(history_store) or "0000"
    if not catalogue.is_active(resolved_subject):
        raise HTTPException(status_code=422, detail=INACTIVE_SUBJECT_MESSAGE)
    with meter.job(usage) as job:
        quiz, reused_prompts = _build_quiz(
            settings,
            history_store,
            gemini_client,
            bank_service,
            caller_id,
            school_ids,
            subject_code=resolved_subject,
            count=count,
            topics=topics,
        )
        if not quiz.questions:
            job.abandon()
        elif persist is not None:
            persist(quiz, reused_prompts)
    return quiz, reused_prompts


@router.post("/quizzes/preview", response_model=QuizPreviewDTO)
def quiz_preview(
    actor: Annotated[TeamActor, Depends(_TEAM_QUIZ)],
    usage: Annotated[
        UsageGrantContext,
        Depends(
            require_usage(MeteredAction.PREVIEW_QUIZ, target=_preview_quiz_target, team=_TEAM_QUIZ)
        ),
    ],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
    settings: Annotated[Settings, Depends(get_settings)],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
    gemini_client: Annotated[GeminiClient, Depends(get_gemini_client)],
    class_service: Annotated[ClassService, Depends(get_class_service)],
    bank_service: Annotated[QuestionBankService, Depends(get_question_bank_service)],
    catalogue: Annotated[CatalogueService, Depends(get_catalogue_service)],
    subject_code: str = "",
    count: _QuizCount = 4,
    topics: list[str] | None = None,
) -> QuizPreviewDTO:
    """Preview a quiz assembled from existing questions, topping up via generation.

    The preview is scoped to the acting teacher (``actor.lead_teacher_user_id``:
    the caller's own id, or the lead's for an assistant) rather than read from a
    process-global pool — see :func:`_existing_questions`.
    """
    # The guard has already parsed the token subject (401 otherwise), so this is the
    # acting teacher's id as a UUID: the caller's own, or the lead's for an assistant.
    caller_uuid = actor.lead_teacher_user_id
    quiz, _reused = _build_quiz_metered(
        meter,
        usage,
        settings,
        history_store,
        gemini_client,
        bank_service,
        caller_uuid,
        class_service.member_school_ids(caller_uuid),
        subject_code=subject_code,
        count=count,
        topics=topics,
        catalogue=catalogue,
    )
    return _quiz_to_preview(quiz)


@router.post("/quizzes/generate", response_model=QuizPreviewDTO)
def quiz_generate(
    actor: Annotated[TeamActor, Depends(_TEAM_QUIZ)],
    usage: Annotated[
        UsageGrantContext,
        Depends(
            require_usage(
                MeteredAction.GENERATE_QUIZ, target=_generate_quiz_target, team=_TEAM_QUIZ
            )
        ),
    ],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
    settings: Annotated[Settings, Depends(get_settings)],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
    gemini_client: Annotated[GeminiClient, Depends(get_gemini_client)],
    class_service: Annotated[ClassService, Depends(get_class_service)],
    bank_service: Annotated[QuestionBankService, Depends(get_question_bank_service)],
    catalogue: Annotated[CatalogueService, Depends(get_catalogue_service)],
    subject_code: str = "",
    count: _QuizCount = 5,
    topics: list[str] | None = None,
) -> QuizPreviewDTO:
    """Generate a full quiz and persist it to the question bank.

    Writes bank rows instead of a JSON file (``docs/quiz-model.md`` §2:
    "``/quizzes/generate`` writes bank rows instead of a JSON file") —
    ``source=generated``, ``difficulty_source=declared_by_generator``, and
    ``owner_id=`` the generating teacher (their generation, their pool per
    §1.3's visibility tiers), never the ``owner_id=NULL`` the one-shot
    legacy on-disk importer uses. This is now the *only* path that ever
    fills the bank's generated pool (D3.7 consequence): the bank ships
    empty, and stays empty for a subject until a teacher generates here.
    """
    # The guard has already parsed the token subject (401 otherwise), so this is the
    # acting teacher's id as a UUID: the caller's own, or the lead's for an assistant.
    caller_uuid = actor.lead_teacher_user_id

    def _persist(quiz: GeneratedQuiz, reused_prompts: set[str]) -> None:
        # Only genuinely new questions are written back: a question the builder
        # reused *from* the bank is already a row there, and re-inserting it
        # would inflate the pool count on every generate (see :func:`_build_quiz`).
        fresh = GeneratedQuiz(
            subject_code=quiz.subject_code,
            questions=[q for q in quiz.questions if q.prompt not in reused_prompts],
        )
        bank_service.add_questions(generated_questions_to_bank_rows(fresh, owner_id=caller_uuid))

    quiz, _reused = _build_quiz_metered(
        meter,
        usage,
        settings,
        history_store,
        gemini_client,
        bank_service,
        caller_uuid,
        class_service.member_school_ids(caller_uuid),
        subject_code=subject_code,
        count=count,
        topics=topics,
        persist=_persist,
        catalogue=catalogue,
    )
    return _quiz_to_preview(quiz)


# ---------------------------------------------------------------------------
# Classes.
#
# The class CRUD/roster/enrolment routes themselves live in
# ``lemely.web.routers.classes`` (P3.1, D3.1) on top of the DB-backed class
# model. ``_student_row`` stays here because it is a roster-row *analytics*
# helper (built from a student's history) reused by that router, alongside
# ``_latest_records``/``_mean``/``_aggregate_history_weaknesses``/
# ``_student_delta``/``_GRADE_ORDER``/``_AT_RISK_GRADES`` above.
# ---------------------------------------------------------------------------


def _student_row(
    history: StudentHistory,
    *,
    display_name: str,
    student_id: str,
    now: datetime,
    acks: dict[tuple[str, AtRiskReason], AtRiskAcknowledgementRow],
    targets: Mapping[str, str] | None = None,
) -> StudentRowDTO | None:
    """Build a roster row from a student's history, or ``None`` if empty.

    ``display_name``/``student_id`` come from the real class roster (D3.1) —
    ``history.student_id`` is the raw user-id key used to address the history
    store, not a human name.

    The row exists for any student with *any* recorded activity, but every
    grade/mark field on it reads the latest **grade-bearing** record
    (``docs/quiz-model.md`` §5) — a quiz has no grade and its mark is out of a
    quiz total, not a paper total. A student whose only activity is quizzes
    therefore appears on the roster with an empty grade and no mark, which is
    the honest reading: they are here, they have done work, and they have no
    paper grade yet. ``grade=""`` is the same "no grade" value
    ``DbHistoryStore`` already produces for an attempt with a NULL grade, so
    this introduces no new state for the frontend to handle.

    ``paperCount`` (added P3.7 chunk a, D3.12) counts :func:`is_paper`
    records — origin only, deliberately narrower than the grade-bearing
    filter above: it says "papers", so a past paper whose grade came back
    unreadable still counts, but a quiz never does (D3.9). ``lastActiveAt``
    is unfiltered by origin — a quiz is activity too, matching the
    inactivity rule sitting beside it. ``flags`` runs the D3.3 engine
    (``assess_at_risk``) and converts every fired flag through the single
    ``_at_risk_flag_dto`` helper (``now``/``acks`` threaded in for exactly
    that), so this roster's acknowledged state can never drift from T-01/
    T-05/T-06's reading of the same flag. ``targets`` (subject code -> target
    grade, P4.3/D4.5) is this student's own bulk-loaded slice of
    ``StudentProfileService.target_grades_for_many`` — passed straight through
    to ``assess_at_risk`` so rule 2 can fire.
    """
    if not history.records:
        return None
    latest = latest_grade_bearing(history.records)
    weakest = (
        min(latest.weak_areas, key=lambda a: a.accuracy, default=None)
        if latest is not None
        else None
    )
    assessment = assess_at_risk(history, now=now, targets=targets)
    return StudentRowDTO(
        name=display_name,
        studentId=student_id,
        grade=latest.grade if latest is not None else "",
        mark=f"{latest.awarded_marks}/{latest.maximum_marks}" if latest is not None else "",
        delta=_student_delta(history),
        weakTopic=weakest.topic if weakest is not None else None,
        gradeAtRisk=latest is not None and latest.grade in _AT_RISK_GRADES,
        paperCount=sum(1 for record in history.records if is_paper(record)),
        lastActiveAt=history.records[-1].recorded_at,
        flags=[
            _at_risk_flag_dto(flag, student_id=student_id, acks=acks) for flag in assessment.flags
        ],
    )


def _visible_students(service: ClassService, auth: AuthContext) -> dict[str, RosterEntry]:
    """Union of every roster in every class the caller may see (D3.1 tenancy).

    The single authorization gate every student-scoped teacher route (P3.3:
    the overview, ``GET /teacher/students/{id}``, ``GET /teacher/at-risk``)
    is built on: a teacher/school_admin may reach a student only if that
    student appears in the roster of at least one class the caller
    owns/administers. ``ClassService.list_classes`` already returns ``[]`` for
    platform_admin (no super-role bypass, D1.6/D1.10), so this is always empty
    for them too — there is no separate case to special-case here.

    When a class appears in more than one roster this iterates (unlikely
    given ownership is per-teacher, but school_admin scope could theoretically
    overlap two classes with the same enrolled student) the later class simply
    overwrites the earlier ``RosterEntry`` for that student id; both carry the
    same identity, so this is harmless.
    """
    visible: dict[str, RosterEntry] = {}
    for row in service.list_classes(auth.user_id, auth.role):
        for entry in service.roster(auth.user_id, auth.role, row.class_id):
            visible[str(entry.student_id)] = entry
    return visible


def _acknowledgement_index(
    ack_service: AtRiskAckService,
    auth: AuthContext,
    *,
    student_ids: list[str] | None = None,
) -> dict[tuple[str, AtRiskReason], AtRiskAcknowledgementRow]:
    """String-keyed index of every at-risk ack the caller has recorded (D3.5).

    Loaded once per request and threaded through ``_at_risk_flag_dto`` so
    T-01 (overview), T-05 (student detail), and T-06 (at-risk list) all read
    the identical acknowledged/unacknowledged state for the same flag — the
    shared-helper discipline D3.3/D3.4 already established for "at risk"
    itself and for weaknesses, now applied to acknowledgement (D3.5's "how to
    apply"). Keyed by ``str`` student id (not ``uuid.UUID``) because every
    caller here already holds a plain ``str`` id (``history.student_id``,
    ``str(entry.student_id)``) — converting at the one shared boundary
    avoids repeating the conversion at every call site.

    ``student_ids`` narrows the underlying query to a single student for T-05
    (which only ever needs one student's acks); omitted for T-01/T-06, which
    need every ack the caller has recorded across their whole roster in one
    round trip (``AtRiskAckService.load_for_teacher``'s N+1-avoidance).
    """
    raw = ack_service.load_for_teacher(auth.user_id, student_ids=student_ids)
    return {(str(student_id), reason): row for (student_id, reason), row in raw.items()}


# ---------------------------------------------------------------------------
# Overview.
# ---------------------------------------------------------------------------


@router.get("/teacher/overview", response_model=OverviewDTO)
def teacher_overview(
    actor: Annotated[TeamActor, Depends(_TEAM_VIEW)],
    service: Annotated[ClassService, Depends(get_class_service)],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
    review_service: Annotated[ReviewService, Depends(get_review_service)],
    ack_service: Annotated[AtRiskAckService, Depends(get_at_risk_ack_service)],
    profile_service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
) -> OverviewDTO:
    """Return headline stats plus at-risk students, all from history/analytics.

    Scoped to the union of the caller's own classes (``_visible_students``,
    D3.1) — this route used to call ``history_store.list_students()``, i.e.
    *every* student in the store regardless of owner, and built each at-risk
    student's ``name`` from the raw ``history.student_id`` (a uuid, not a
    human name). Both were the one remaining instance of the cross-tenant leak
    P3.1 fixed everywhere else (``/teacher/classes``, ``/classes/{id}``); this
    closes it and names students from their real ``RosterEntry.display_name``.
    A teacher with no classes gets a coherent empty overview (zeros, an empty
    at-risk list), never a 500 and never someone else's students.

    ``retention`` (lesson-retention minutes) has no backend source and is always
    empty. At-risk students are those flagged by the D3.3 rules engine
    (declining trend / predicted below target / inactive) — see ``_at_risk``.
    Each flag carries its acknowledged state (D3.5) via ``_acknowledgement_index``.
    """
    auth = actor.auth
    try:
        visible = _visible_students(service, auth)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    histories = [
        (history_store.load(student_id), entry.display_name)
        for student_id, entry in visible.items()
    ]
    # Group mean is a percentage claim, so it sees each student's latest
    # *paper*, never their latest quiz (``docs/quiz-model.md`` §5).
    latest = [
        record
        for history, _ in histories
        if (record := latest_grade_bearing(history.records)) is not None
    ]

    average = _mean([r.percentage for r in latest])
    # ``total`` counts review-queue items, not papers: the queue holds one row
    # per flagged question per reason, so one paper can contribute several.
    queue_page = review_service.list_queue(auth.user_id, auth.role)
    needs_review = queue_page.total
    buckets = _confidence_buckets(row.confidence_score for row in queue_page.rows)
    paper_count = sum(
        1 for history, _ in histories for record in history.records if is_paper(record)
    )
    acks = _acknowledgement_index(ack_service, auth)
    targets_by_student = profile_service.target_grades_for_many(visible.keys())
    at_risk_students = _at_risk(
        histories, now=datetime.now(UTC), acks=acks, targets_by_student=targets_by_student
    )
    recent_activity = _recent_activity(histories)

    stats = [
        StatCardDTO(
            key="Papers graded",
            # Counts papers, so ``is_paper`` (origin only) rather than
            # ``is_grade_bearing``: a past paper whose grade came back
            # unreadable is still a paper the student sat and this teacher had
            # marked, but a quiz is not a paper and must not inflate the count
            # of a card that says "papers" (``docs/quiz-model.md`` §5).
            value=str(paper_count),
            unit="papers",
        ),
        StatCardDTO(
            key="Need your eyes",
            value=str(needs_review),
            unit="items",
            valueTone="err" if needs_review else "t1",
            footTone="err" if needs_review else "t2",
        ),
        StatCardDTO(
            key="Group mean",
            value=str(round_half_up(average)) if average is not None else "—",
            unit="%",
            footTone="ok",
        ),
        StatCardDTO(
            key="At risk",
            value=str(len(at_risk_students)),
            unit="students",
            valueTone="err" if at_risk_students else "t1",
        ),
    ]
    return OverviewDTO(
        stats=stats,
        atRisk=at_risk_students,
        retention=[],
        recentActivity=recent_activity,
        paperCount=paper_count,
        pendingReviewCount=needs_review,
        reviewConfidenceBuckets=buckets,
        reviewEstimateMinutes=_review_estimate_minutes(needs_review),
        reviewConfidenceThreshold=REVIEW_CONFIDENCE_THRESHOLD,
    )


_RECENT_ACTIVITY_LIMIT = 8


def _recent_activity(
    histories: list[tuple[StudentHistory, str]], *, limit: int = _RECENT_ACTIVITY_LIMIT
) -> list[RecentActivityDTO]:
    """Flatten every visible student's records into one recency-sorted feed.

    T-01 item 4 ("submissions across their classes", D3.12) — spans papers
    *and* quizzes because the spec says "submissions", not "papers". Built
    from the exact ``histories`` list ``teacher_overview`` already loaded for
    ``stats``/``atRisk`` above; no new query. ``grade`` reads
    ``is_grade_bearing`` per record — a quiz has no grade and reports
    ``None`` here rather than the student's last *paper* grade, which would
    misattribute someone else's evidence to this submission (the exact
    mistake D3.9 exists to prevent). Sorted most-recent-first (``recorded_at``
    strings compare correctly as ISO-8601 UTC — the same convention
    ``lemely.core.class_analytics.cohort_trend`` already relies on) and
    capped at ``limit`` (a dashboard tile, not a full history browser).
    """
    entries = [
        (record, history.student_id, display_name)
        for history, display_name in histories
        for record in history.records
    ]
    entries.sort(key=lambda item: item[0].recorded_at, reverse=True)
    return [
        RecentActivityDTO(
            studentId=student_id,
            studentName=display_name,
            subjectCode=record.metadata.subject_code,
            percentage=record.percentage,
            grade=record.grade if is_grade_bearing(record) else None,
            recordedAt=record.recorded_at,
            origin=record.origin,
        )
        for record, student_id, display_name in entries[:limit]
    ]


SECONDS_PER_REVIEW = 20
"""Heuristic seconds a teacher spends per review item; the UI labels the result "about"."""


def _confidence_buckets(confidences: Iterable[float | None]) -> list[int]:
    """Count pending review items per 10% confidence band (band 9 includes 1.0).

    Missing and non-finite (NaN, infinite) confidences belong to no band.
    """
    buckets = [0] * 10
    for value in confidences:
        if value is None or not math.isfinite(value):
            continue
        buckets[min(9, max(0, int(value * 10)))] += 1
    return buckets


def _review_estimate_minutes(pending: int) -> int:
    return math.ceil(pending * SECONDS_PER_REVIEW / 60)


def _previous_grade(records: Sequence[PaperRecord]) -> str | None:
    """Grade of the grade-bearing paper before the latest one, or None.

    Only papers of the latest paper's subject count: a Maths grade is not a
    "previous" Physics grade. ``grade_bearing`` keeps records oldest first
    (``latest_grade_bearing`` takes ``[-1]``), so the previous paper is ``[-2]``.
    An unchanged grade is still returned; the UI decides how to show it.
    """
    bearing = grade_bearing(records)
    if not bearing:
        return None
    subject = bearing[-1].metadata.subject_code
    same_subject = [r for r in bearing if r.metadata.subject_code == subject]
    return same_subject[-2].grade if len(same_subject) >= 2 else None


def _at_risk(
    histories: list[tuple[StudentHistory, str]],
    *,
    now: datetime,
    acks: dict[tuple[str, AtRiskReason], AtRiskAcknowledgementRow],
    targets_by_student: Mapping[str, Mapping[str, str]] | None = None,
) -> list[AtRiskStudentDTO]:
    """Identify at-risk students via the D3.3 rules engine.

    ``histories`` pairs each student's history with their real
    ``RosterEntry.display_name`` (D3.1/P3.3) — ``AtRiskStudentDTO.name`` used
    to be the raw ``history.student_id`` (a uuid), which this signature makes
    impossible to regress back to.

    Runs ``lemely.core.at_risk.assess_at_risk`` (declining trend / predicted
    below target / inactive, combined with OR) over each student's history.
    ``targets_by_student`` (subject code -> target grade, per student id;
    P4.3/D4.5) is the caller's single bulk load from
    ``StudentProfileService.target_grades_for_many`` over the whole roster —
    never one query per student in this loop. A student absent from the
    mapping, or with no target for their latest subject, simply leaves rule 2
    ``NOT_EVALUABLE`` for them. Supersedes the old "grade in {D,E,U} or any
    negative delta" heuristic, which matched none of the three specified
    rules and carried no reason label.

    ``acks`` (D3.5, P3.4b) is the caller's :func:`_acknowledgement_index`,
    threaded through to :func:`_at_risk_flag_dto` so this route reports the
    identical acknowledged state T-05/T-06 do for the same flag.
    """
    at_risk: list[AtRiskStudentDTO] = []
    for history, display_name in histories:
        if not history.records:
            continue
        targets = (targets_by_student or {}).get(history.student_id)
        assessment = assess_at_risk(history, now=now, targets=targets)
        if not assessment.flags:
            continue
        # ``grade``/``weakTopic`` describe the student's standing, which only a
        # real paper establishes (``docs/quiz-model.md`` §5). A student flagged
        # purely on inactivity may legitimately have no paper at all — the
        # flag still stands, the grade is honestly empty.
        latest = latest_grade_bearing(history.records)
        weakest = (
            min(latest.weak_areas, key=lambda a: a.accuracy, default=None)
            if latest is not None
            else None
        )
        at_risk.append(
            AtRiskStudentDTO(
                name=display_name,
                grade=latest.grade if latest is not None else "",
                previousGrade=_previous_grade(history.records),
                delta=_student_delta(history),
                weakTopic=weakest.topic if weakest is not None else None,
                flags=[
                    _at_risk_flag_dto(flag, student_id=history.student_id, acks=acks)
                    for flag in assessment.flags
                ],
            )
        )
    return at_risk


def _at_risk_flag_dto(
    flag: AtRiskFlag,
    *,
    student_id: str,
    acks: dict[tuple[str, AtRiskReason], AtRiskAcknowledgementRow],
) -> AtRiskFlagDTO:
    """Convert a core ``AtRiskFlag`` to its wire DTO.

    Core evidence models are snake_case (D2.2-style domain naming); this
    module's DTOs are camelCase throughout (mirrors the frontend TS types), so
    the evidence dict keys are translated explicitly rather than passed through
    ``model_dump()`` verbatim.

    **The single point that populates ``acknowledged`` (D3.5, P3.4b).** Every
    teacher-facing caller (the overview, student detail, the at-risk list)
    must route through here rather than checking ``acks`` itself — that is
    exactly the shared-helper discipline D3.5's "how to apply" note demands,
    and the reason this function takes ``student_id``/``acks`` instead of
    staying a pure ``AtRiskFlag -> AtRiskFlagDTO`` converter: bolting the ack
    lookup onto three call sites independently is precisely how "at risk" and
    "weaknesses" each drifted once before (D3.3/D3.4). A flag reads
    acknowledged only when a stored ack exists for
    ``(student_id, flag.reason)`` **and** its ``evidence_fingerprint`` still
    equals :func:`~lemely.core.at_risk.flag_fingerprint` of *this* flag — an
    ack whose evidence has moved on is silently treated as absent, never
    surfaced as stale reassurance.
    """
    ack = acks.get((student_id, flag.reason))
    acknowledged: AtRiskAcknowledgementDTO | None = None
    if ack is not None and ack.evidence_fingerprint == flag_fingerprint(flag):
        acknowledged = AtRiskAcknowledgementDTO(
            acknowledgedBy=str(ack.acknowledged_by),
            acknowledgedAt=ack.acknowledged_at.isoformat(),
            note=ack.note,
        )
    evidence = flag.evidence
    payload: dict[str, float | int | str | list[float]]
    if isinstance(evidence, DecliningTrendEvidence):
        payload = {"percentages": evidence.percentages}
    elif isinstance(evidence, BelowTargetEvidence):
        payload = {
            "targetGrade": evidence.target_grade,
            "predictedGrade": evidence.predicted_grade,
            "positionsBelow": evidence.positions_below,
        }
    elif isinstance(evidence, InactivityEvidence):
        payload = {
            "daysInactive": evidence.days_inactive,
            "lastActiveAt": evidence.last_active_at,
        }
    else:
        raise TypeError(f"Unhandled AtRiskFlag evidence type: {type(evidence)!r}")
    return AtRiskFlagDTO(
        reason=flag.reason.value,
        summary=flag.summary,
        evidence=payload,
        acknowledged=acknowledged,
    )


# ---------------------------------------------------------------------------
# Student detail (teacher view) — T-05.
# ---------------------------------------------------------------------------


def _parse_recorded_at(value: str) -> datetime | None:
    """Defensively parse a ``PaperRecord.recorded_at`` ISO string.

    A private per-module copy, matching the existing convention: both
    ``lemely.core.at_risk`` and ``lemely.core.class_analytics`` (and
    ``lemely.db.history_repo``/``lemely.db.attempt_repo``) each carry their own
    copy of this exact defensive-parse rather than reaching across modules for
    a leading-underscore helper.
    """
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


class _BoundaryResolver(Protocol):
    """Anything that resolves a sitting's percent grade thresholds."""

    def resolve(self, metadata: ExamMetadata) -> tuple[dict[str, float], str]: ...


def _subject_predictions(
    history: StudentHistory, boundaries: _BoundaryResolver | None = None
) -> list[SubjectPredictionDTO]:
    """Group a student's history by subject and report the latest grade/pct.

    ``predictedGrade`` is the student's latest recorded grade for that
    subject — the same domain notion of "predicted grade"
    ``lemely.core.at_risk`` already uses for its below-target rule
    (``history.records[-1].grade``), not a second, differently-computed
    forecast that could disagree with the at-risk engine's own reading of the
    same data.

    Grade-bearing records only, for exactly that reason: ``at_risk``'s
    below-target rule filters the same way (``docs/quiz-model.md`` §5), so
    reading quizzes here would make this screen's predicted grade disagree
    with the at-risk badge sitting beside it. A subject with only quiz
    activity produces no row at all rather than a row predicting ``""``.

    ``previousGrade`` is the grade of the paper before the latest in that
    subject; ``gradeLinePercent`` is the boundary for the predicted grade on
    the latest paper's own sitting (``None`` without a resolver).
    """
    by_subject: dict[str, list[PaperRecord]] = {}
    for record in grade_bearing(history.records):
        by_subject.setdefault(record.metadata.subject_code, []).append(record)
    out: list[SubjectPredictionDTO] = []
    for code, records in sorted(by_subject.items()):
        latest = records[-1]
        line: float | None = None
        if boundaries is not None:
            thresholds, _source = boundaries.resolve(latest.metadata)
            line = thresholds.get(latest.grade)
        out.append(
            SubjectPredictionDTO(
                subjectCode=code,
                predictedGrade=latest.grade,
                latestPercentage=latest.percentage,
                paperCount=len(records),
                subjectName=get_profile(code).name or code,
                previousGrade=records[-2].grade if len(records) > 1 else None,
                gradeLinePercent=line,
            )
        )
    return out


def _paper_id(record: PaperRecord) -> str:
    """Human paper identity: ``"0625/32"`` (subject/paper+variant)."""
    m = record.metadata
    return f"{m.subject_code}/{m.paper_number}{m.paper_variant}"


def _attempt_dto(record: PaperRecord, open_reviews: Mapping[str, int] | None = None) -> AttemptDTO:
    """Convert one recorded paper into its T-05 attempt-history row."""
    m = record.metadata
    return AttemptDTO(
        paperId=_paper_id(record),
        subjectCode=m.subject_code,
        paperNumber=m.paper_number,
        paperVariant=m.paper_variant,
        awardedMarks=record.awarded_marks,
        maximumMarks=record.maximum_marks,
        percentage=record.percentage,
        grade=record.grade,
        recordedAt=record.recorded_at,
        attemptId=record.attempt_id,
        sessionMonth=m.session_month,
        sessionYear=m.session_year,
        openReviews=(open_reviews or {}).get(record.attempt_id or "", 0),
    )


def _student_engagement_dto(history: StudentHistory, *, now: datetime) -> StudentEngagementDTO:
    """This student's own activity stats, purely from ``recorded_at`` values.

    ``lastActiveAt``/``daysSinceLastSubmission`` read **all** records: a quiz
    is activity, and ``at_risk``'s inactivity rule counts it the same way
    (``docs/quiz-model.md`` §5) — a screen that told a teacher a student had
    been silent for 20 days while the at-risk engine saw them last week would
    be reporting on a different student than the badge next to it.
    ``totalPapers`` says *papers*, so it counts only those (``is_paper``).
    """
    if not history.records:
        return StudentEngagementDTO(totalPapers=0, lastActiveAt=None, daysSinceLastSubmission=None)
    last = history.records[-1]
    last_active = _parse_recorded_at(last.recorded_at)
    days_since = (now - last_active).days if last_active is not None else None
    return StudentEngagementDTO(
        totalPapers=sum(1 for record in history.records if is_paper(record)),
        lastActiveAt=last.recorded_at,
        daysSinceLastSubmission=days_since,
    )


def _student_detail_dto(
    entry: RosterEntry,
    history: StudentHistory,
    *,
    now: datetime,
    acks: dict[tuple[str, AtRiskReason], AtRiskAcknowledgementRow],
    targets: Mapping[str, str] | None = None,
    boundaries: _BoundaryResolver | None = None,
    open_reviews: Mapping[str, int] | None = None,
) -> StudentDetailDTO:
    """Build the T-05 student-detail DTO from one student's real history.

    Reuses ``aggregate_weaknesses_from_history`` (weaknesses),
    ``assess_at_risk``/``_at_risk_flag_dto`` (at-risk status — never a second,
    re-implemented translation), and this module's own subject/attempt/
    engagement helpers. Integrity signals are deliberately absent: see the
    route docstring. ``acks`` (D3.5, P3.4b) threads the caller's
    :func:`_acknowledgement_index` through to ``_at_risk_flag_dto`` so this
    screen reports the identical acknowledged state T-01/T-06 do. ``targets``
    (subject code -> target grade, P4.3/D4.5) is this student's own
    ``StudentProfileService.target_grades_for`` result, passed through to
    ``assess_at_risk`` so rule 2 can fire.
    """
    assessment = assess_at_risk(history, now=now, targets=targets)
    student_id = str(entry.student_id)
    # ``attempts``/``trend`` are the paper-history table and the percentage
    # sparkline — both paper-comparison claims, both grade-bearing only
    # (``docs/quiz-model.md`` §5). A quiz listed here would render as
    # "0625/11", the synthetic paper identity the marking call needed, against
    # a percentage out of a quiz total. ``weaknesses`` below is deliberately
    # unfiltered: a weakness is a weakness whatever revealed it.
    paper_records = grade_bearing(history.records)
    return StudentDetailDTO(
        studentId=student_id,
        displayName=entry.display_name,
        subjects=_subject_predictions(history, boundaries),
        attempts=[_attempt_dto(r, open_reviews) for r in reversed(paper_records)],
        weaknesses=[
            StudentWeaknessDTO(
                topic=w.topic,
                lostMarks=w.lost_marks,
                maximumMarks=w.maximum_marks,
                accuracy=w.accuracy,
                questionIds=w.question_ids,
            )
            for w in aggregate_weaknesses_from_history(history).weak_areas
        ],
        trend=[
            StudentTrendPointDTO(
                recordedAt=r.recorded_at,
                percentage=r.percentage,
                subjectCode=r.metadata.subject_code,
            )
            for r in paper_records
        ],
        isAtRisk=assessment.is_at_risk,
        atRiskFlags=[
            _at_risk_flag_dto(flag, student_id=student_id, acks=acks) for flag in assessment.flags
        ],
        engagement=_student_engagement_dto(history, now=now),
    )


@router.get("/teacher/students/{student_id}", response_model=StudentDetailDTO)
def teacher_student_detail(
    student_id: str,
    actor: Annotated[TeamActor, Depends(_TEAM_VIEW)],
    service: Annotated[ClassService, Depends(get_class_service)],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
    ack_service: Annotated[AtRiskAckService, Depends(get_at_risk_ack_service)],
    profile_service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
    boundaries: Annotated[GradeBoundaryStore, Depends(get_boundary_store)],
    cells: Annotated[ExamCellsRepository, Depends(get_exam_cells_repo)],
) -> StudentDetailDTO:
    """Return T-05's full student detail for one student (P3.3).

    Subjects and predicted grades, full attempt history, weakness list with
    evidence, this student's own trend series, at-risk status with reasons and
    evidence (reusing ``assess_at_risk``/``_at_risk_flag_dto``), and
    activity/engagement. Each at-risk flag's acknowledged state (D3.5,
    P3.4b) is populated identically to T-01/T-06.

    **Authz is the whole point of this route.** A teacher/school_admin may see
    a student ONLY if that student is enrolled in one of the caller's own
    classes (``_visible_students`` — the union of every roster the caller may
    see, D3.1). A student who exists but is in nobody's class the caller
    owns/administers is a 403; a student id matching no user at all is a 404;
    a malformed (non-UUID) id is a clean 422. platform_admin always sees no
    classes (``ClassService.list_classes``), so this is always 403 for them —
    no super-role bypass (D1.6/D1.10).

    Note honestly what that 403-vs-404 split *is*: a user-existence oracle. An
    authenticated staff caller who probes an id learns whether it belongs to a
    real user, even when they may not see that user. This is a deliberate,
    accepted trade — it matches the class routes' established behaviour
    (``get_class``), and user ids are random 122-bit UUIDs, so enumerating
    them is infeasible rather than merely discouraged. It is recorded here
    because the alternative (collapsing both to 404) is the textbook advice,
    and a future reader should see that the deviation was a decision, not an
    oversight. No student *data* crosses a tenancy boundary either way.

    **Integrity signals are deliberately omitted from the response**, not
    stubbed as an always-empty field: a persisted :class:`PaperRecord` carries
    only totals, weak-areas, and metadata, never the per-question answers
    that plagiarism/AI-content detection needs (those checks run only in the
    live, in-process ``/papers/{id}/grade`` flow, whose paper store is keyed by
    an ephemeral paper id, not yet a verified real-student identity — see
    ``upload_paper``'s docstring). There is nothing honest to compute here.
    """
    auth = actor.auth
    try:
        visible = _visible_students(service, auth)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    entry = visible.get(student_id)
    if entry is not None:
        history = history_store.load(student_id)
        acks = _acknowledgement_index(ack_service, auth, student_ids=[student_id])
        targets = profile_service.target_grades_for(student_id)
        attempt_ids = [r.attempt_id for r in history.records if r.attempt_id]
        # Count only what the caller's review queue lists (#394): it hides the
        # items of a paper unshared from every one of the caller's classes that
        # rosters this student, so counting them would promise work it won't show.
        _, student_classes = visible_rosters(service, auth.user_id, auth.role)
        hidden = cells.unshared_from_all(attempt_ids, student_classes.get(entry.student_id, set()))
        open_reviews = cells.open_review_counts([a for a in attempt_ids if a not in hidden])
        return _student_detail_dto(
            entry,
            history,
            now=datetime.now(UTC),
            acks=acks,
            targets=targets,
            boundaries=boundaries,
            open_reviews=open_reviews,
        )
    try:
        exists = service.user_exists(student_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not exists:
        raise HTTPException(status_code=404, detail=f"Unknown student: {student_id}")
    raise HTTPException(
        status_code=403, detail=f"Student {student_id} is not in any of the caller's classes"
    )


# ---------------------------------------------------------------------------
# At-risk list — T-06.
# ---------------------------------------------------------------------------


def _grade_severity_rank(grade: str) -> int:
    """Position of ``grade`` on the ladder (0 = A*, higher = worse).

    An unrecognised grade defensively ranks as the mildest possible (``-1``),
    mirroring ``lemely.core.at_risk``'s "unrecognised = not fired" judgment
    call rather than crashing the sort.
    """
    return _GRADE_ORDER.index(grade) if grade in _GRADE_ORDER else -1


def _at_risk_severity_key(entry: AtRiskListEntryDTO) -> tuple[int, int]:
    """Sort key for T-06: most flags first, then worst grade first.

    Documented severity definition (per the P3.3 brief): **flag count
    descending**, then **worst latest grade** (furthest down
    ``GRADE_ORDER``) **first**. A student flagged by all three D3.3 rules
    outranks one flagged by one rule regardless of grade; among
    equally-flagged students, the one with the worse grade surfaces first.
    """
    return (-len(entry.flags), -_grade_severity_rank(entry.grade))


@router.get("/teacher/at-risk", response_model=AtRiskListDTO)
def teacher_at_risk_list(
    actor: Annotated[TeamActor, Depends(_TEAM_VIEW)],
    service: Annotated[ClassService, Depends(get_class_service)],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
    ack_service: Annotated[AtRiskAckService, Depends(get_at_risk_ack_service)],
    profile_service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
    reason: str | None = None,
    acknowledged: bool | None = None,
) -> AtRiskListDTO:
    """Return every flagged student across the caller's own classes (T-06).

    Reuses ``assess_at_risk`` (never a fourth at-risk heuristic) over each
    roster entry in each class the caller owns/administers — never a student
    outside that scope, and never every student in the store. ``reason``
    (optional query param) filters to students carrying at least one flag
    whose ``AtRiskReason.value`` matches; an unrecognised reason value simply
    yields no matches, never a 500. Sorted by severity — see
    ``_at_risk_severity_key`` for the exact, documented definition.

    ``acknowledged`` (P3.4b/D3.5) filters to students carrying at least one
    flag whose acknowledged state (see ``_at_risk_flag_dto``) matches; a
    student flagged by both an acknowledged and an unacknowledged reason
    passes either filter, and — mirroring ``reason``'s existing
    entry-vs-flag granularity — the ``flags`` list on a matching entry still
    carries *every* flag for that student, not just the matching one (D3.5:
    an acknowledged flag is never removed from a response, only tagged).
    Omitting the parameter returns both states, unfiltered.

    Target grades (P4.3/D4.5) are loaded once across every roster via
    ``StudentProfileService.target_grades_for_many`` — every class's roster is
    gathered first so this stays a single bulk query for the whole list
    rather than one per student across potentially many classes.
    """
    auth = actor.auth
    try:
        rows = service.list_classes(auth.user_id, auth.role)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    now = datetime.now(UTC)
    acks = _acknowledgement_index(ack_service, auth)
    rosters = [(row, service.roster(auth.user_id, auth.role, row.class_id)) for row in rows]
    all_student_ids = [
        str(roster_entry.student_id) for _, roster in rosters for roster_entry in roster
    ]
    targets_by_student = profile_service.target_grades_for_many(all_student_ids)
    entries: list[AtRiskListEntryDTO] = []
    for row, roster in rosters:
        for roster_entry in roster:
            student_id = str(roster_entry.student_id)
            history = history_store.load(student_id)
            if not history.records:
                continue
            assessment = assess_at_risk(
                history, now=now, targets=targets_by_student.get(student_id)
            )
            if not assessment.flags:
                continue
            if reason is not None and reason not in {f.reason.value for f in assessment.flags}:
                continue
            flags_dto = [
                _at_risk_flag_dto(flag, student_id=student_id, acks=acks)
                for flag in assessment.flags
            ]
            if acknowledged is not None and not any(
                (f.acknowledged is not None) == acknowledged for f in flags_dto
            ):
                continue
            # Latest *paper* grade, matching the overview's at-risk rows
            # exactly (``_at_risk`` above); empty when the student has only
            # quiz activity (``docs/quiz-model.md`` §5).
            latest_paper = latest_grade_bearing(history.records)
            entries.append(
                AtRiskListEntryDTO(
                    studentId=student_id,
                    displayName=roster_entry.display_name,
                    classId=str(row.class_id),
                    className=row.name,
                    grade=latest_paper.grade if latest_paper is not None else "",
                    flags=flags_dto,
                )
            )
    entries.sort(key=_at_risk_severity_key)
    return AtRiskListDTO(students=entries)


# ---------------------------------------------------------------------------
# Acknowledge / un-acknowledge an at-risk flag — T-06 (P3.4b, D3.5).
# ---------------------------------------------------------------------------


@router.post(
    "/teacher/at-risk/{student_id}/acknowledge",
    response_model=AtRiskFlagDTO,
)
def acknowledge_at_risk_flag(
    student_id: str,
    body: AcknowledgeAtRiskRequestDTO,
    actor: Annotated[TeamActor, Depends(_TEAM_MANAGE_STUDENTS)],
    service: Annotated[ClassService, Depends(get_class_service)],
    history_store: Annotated[HistoryStoreProtocol, Depends(get_history_store)],
    ack_service: Annotated[AtRiskAckService, Depends(get_at_risk_ack_service)],
    profile_service: Annotated[StudentProfileService, Depends(get_student_profile_service)],
) -> AtRiskFlagDTO:
    """Acknowledge one currently-firing at-risk flag with an optional note (T-06).

    Upserts: acknowledging a reason already acknowledged just refreshes the
    note and re-pins the evidence fingerprint to whatever is firing right now
    (harmless — it is already firing, by construction of this route, so the
    fingerprint cannot change under it in the same request).

    Authz mirrors ``teacher_student_detail``: a student outside the union of
    the caller's own classes is a 403; an id matching no user anywhere is a
    404; a malformed (non-UUID) id is a clean 422 (see that route's docstring
    for the full 403-vs-404 rationale, which applies identically here).

    **Rejects acknowledging a reason that is not currently firing (422).**
    Flags are derived, not stored (D3.3) — there is no persistent flag to
    "acknowledge" unless ``assess_at_risk`` is, right now, actually raising
    ``body.reason`` for this student. This also rejects an unrecognised
    ``reason`` string (not one of ``AtRiskReason``'s values) with the same
    422, since by definition it cannot be firing.
    """
    auth = actor.auth
    try:
        visible = _visible_students(service, auth)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    entry = visible.get(student_id)
    if entry is None:
        try:
            exists = service.user_exists(student_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not exists:
            raise HTTPException(status_code=404, detail=f"Unknown student: {student_id}")
        raise HTTPException(
            status_code=403,
            detail=f"Student {student_id} is not in any of the caller's classes",
        )

    try:
        reason_enum = AtRiskReason(body.reason)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail=f"Unknown at-risk reason: {body.reason!r}"
        ) from exc

    history = history_store.load(student_id)
    targets = profile_service.target_grades_for(student_id)
    assessment = assess_at_risk(history, now=datetime.now(UTC), targets=targets)
    flag = next((f for f in assessment.flags if f.reason == reason_enum), None)
    if flag is None:
        raise HTTPException(
            status_code=422,
            detail=f"Reason {reason_enum.value!r} is not currently firing for this student",
        )

    fingerprint = flag_fingerprint(flag)
    try:
        ack_service.acknowledge(
            auth.user_id,
            auth.role,
            student_id,
            reason_enum,
            fingerprint,
            note=body.note,
        )
    except AtRiskAckOwnershipError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    acks = _acknowledgement_index(ack_service, auth, student_ids=[student_id])
    return _at_risk_flag_dto(flag, student_id=student_id, acks=acks)


@router.delete(
    "/teacher/at-risk/{student_id}/acknowledge/{reason}",
    status_code=204,
)
def unacknowledge_at_risk_flag(
    student_id: str,
    reason: str,
    actor: Annotated[TeamActor, Depends(_TEAM_MANAGE_STUDENTS)],
    service: Annotated[ClassService, Depends(get_class_service)],
    ack_service: Annotated[AtRiskAckService, Depends(get_at_risk_ack_service)],
) -> None:
    """Remove an acknowledgement (T-06). Idempotent.

    A flag with no stored acknowledgement (or an already-unacknowledged one)
    still returns 204. Authz mirrors ``acknowledge_at_risk_flag``: a student outside the
    caller's classes is a 403. Does not require the reason to currently be
    firing (unlike the POST) — un-acknowledging is always safe to attempt,
    even for a reason that has since stopped firing entirely (e.g. the
    student is no longer inactive); there is nothing left to protect by
    rejecting it.
    """
    auth = actor.auth
    try:
        visible = _visible_students(service, auth)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    entry = visible.get(student_id)
    if entry is None:
        try:
            exists = service.user_exists(student_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not exists:
            raise HTTPException(status_code=404, detail=f"Unknown student: {student_id}")
        raise HTTPException(
            status_code=403,
            detail=f"Student {student_id} is not in any of the caller's classes",
        )

    try:
        reason_enum = AtRiskReason(reason)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=f"Unknown at-risk reason: {reason!r}") from exc

    try:
        ack_service.unacknowledge(auth.user_id, auth.role, student_id, reason_enum)
    except AtRiskAckOwnershipError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
