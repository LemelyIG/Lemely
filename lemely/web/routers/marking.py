"""Marking progress, paper check, PDF and teacher recent uploads (redesign L6).

Every route authorises through the table that owns the paper before reading
``marking_progress``: a student through ``uploads`` (owner only), staff through
``teacher_papers`` (DS11 visibility). Unknown, foreign and malformed ids are one 404.
Nothing a route returns carries exception text: a failure shows one of a few fixed
sentences.
"""

from __future__ import annotations

import functools
import tempfile
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

import anyio
import structlog
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import StreamingResponse

from lemely.core.metered_actions import MeteredAction
from lemely.core.object_keys import holds_own_scheme_key, sibling_scheme_key
from lemely.core.schemas import ExamMetadata
from lemely.db.catalogue_repo import PAPER_REFUSAL_MESSAGES, CatalogueService
from lemely.db.history_repo import parse_user_id
from lemely.db.marking_progress_repo import MarkingProgressRepository, ProgressSnapshot
from lemely.db.models.enums import (
    SESSION_MONTH_CHOICES,
    SESSION_MONTH_LABELS,
    ExamBoard,
    Role,
    UploadStatus,
    session_month_choices,
)
from lemely.db.scheme_corpus_repo import SchemeCorpusRepository
from lemely.db.teacher_paper_repo import TeacherPaperRepository, TeacherPaperRow
from lemely.db.upload_repo import StudentUploadRepository, UploadDetail
from lemely.io.gemini import GeminiClient, script_cost_scope
from lemely.io.rasterise import looks_like_pdf
from lemely.io.scan_limits import ScanRejectedError
from lemely.io.scan_metadata import ScanMetadataExtractor
from lemely.io.storage import (
    StorageBackend,
    StorageObjectNotFoundError,
    StorageObjectTooLargeError,
)
from lemely.runtime import sandbox
from lemely.runtime.config import Settings, llm_key_configured
from lemely.web.deps import (
    AuthContext,
    get_catalogue_service,
    get_gemini_client,
    get_scheme_corpus_repo,
    get_settings,
    get_storage_backend,
    get_student_upload_repo,
    get_teacher_paper_repo,
    require_role,
    require_verified_email,
)
from lemely.web.routers import student as student_routes
from lemely.web.routers.student import (
    BEING_MARKED_MESSAGE,
    MARKING_FAILED_MESSAGE,
    marking_run_is_lost,
)
from lemely.web.routers.teacher import _QUEUED_STAGE, NO_SCHEME_MESSAGE
from lemely.web.schemas_marking import (
    DetectResultDTO,
    LinkDTO,
    MarkingProgressDTO,
    PaperChoiceDTO,
    PaperFoundDTO,
    RecentUploadsDTO,
)
from lemely.web.services.cover_link import class_results_of
from lemely.web.services.grading import TEACHER_BINDING_HELD_MESSAGE
from lemely.web.services.marking_progress import (
    SCAN_NOT_CONVERTIBLE_MESSAGE,
    build_progress_dto,
    get_marking_progress_repo,
    pdf_filename,
    progress_event_stream,
    scan_bytes_as_pdf,
)
from lemely.web.services.upload_batches import effective_link, recent_group_dto
from lemely.web.sse import SSE_HEADERS
from lemely.web.upload_utils import (
    MAX_UPLOAD_BYTES,
    SANDBOX_FAILED_DETAIL,
    check_upload_cap,
    sandbox_failure_to_http,
)
from lemely.web.usage import UsageMeter, get_usage_meter, request_from_auth

log = structlog.get_logger(__name__)

#: The one sentence a refused mark scheme gets: the file is not a PDF.
SCHEME_NOT_PDF_MESSAGE = "A mark scheme must be a PDF."

#: The one sentence a paper choice gets when its session is not one the subject's exam board
#: sits (January for a Cambridge subject). New copy: owner to approve.
SESSION_NOT_OFFERED_MESSAGE = "That session is not offered for this subject."

#: The one sentence an upload made before scan and scheme names were kept apart gets when a
#: scheme is attached: its scan sits where the scheme would, so attaching would replace the scan.
SCHEME_NEEDS_REUPLOAD_MESSAGE = (
    "This paper's file is named like a mark scheme, so a scheme cannot be added to it. "
    "Upload the paper again, with its mark scheme."
)

router = APIRouter(prefix="/api")

STAFF_ROLES = (Role.teacher, Role.school_admin, Role.platform_admin)
_TEACHER_STAGES = {"scheme", "extract", "mark"}

#: The only failure sentences a teacher row may show a browser as they are. Any other
#: stored text is ``Grading failed: <exception>`` and is replaced by the generic one.
_TEACHER_FACING_ERRORS = frozenset(
    {NO_SCHEME_MESSAGE, TEACHER_BINDING_HELD_MESSAGE, *PAPER_REFUSAL_MESSAGES}
)


@dataclass(frozen=True, slots=True)
class ResolvedPaper:
    paper_id: uuid.UUID
    owner_kind: Literal["student", "teacher"]
    status: UploadStatus
    lost: bool
    error: str | None
    metadata: ExamMetadata | None
    storage_path: str
    content_type: str | None
    original_filename: str | None
    teacher_stage: str | None
    counter: tuple[int, int] | None
    no_scheme: bool
    link: LinkDTO | None = None  # the uploader's own batch paper only
    refused: bool = False  # a practical test or a retired subject: refused before any charge


def _not_found(paper_id: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"Unknown paper: {paper_id}")


def _teacher_error(stored: str | None) -> str | None:
    """The stored failure text in a form a browser may see."""
    if stored is None:
        return None
    return stored if stored in _TEACHER_FACING_ERRORS else MARKING_FAILED_MESSAGE


def resolve_paper(
    paper_id: str,
    auth: AuthContext,
    upload_repo: StudentUploadRepository,
    teacher_repo: TeacherPaperRepository,
) -> ResolvedPaper:
    """The paper the caller may read, or a 404."""
    role = Role(auth.role)
    if role is Role.student:
        detail = upload_repo.get_detail(user_id=auth.user_id, upload_id=paper_id)
        if detail is None:
            raise _not_found(paper_id)
        lost = marking_run_is_lost(detail.status, detail.updated_at)
        return ResolvedPaper(
            paper_id=detail.id,
            owner_kind="student",
            status=detail.status,
            lost=lost,
            error=None,
            metadata=detail.metadata,
            storage_path=detail.storage_path,
            content_type=detail.content_type,
            original_filename=detail.original_filename,
            teacher_stage=None,
            counter=None,
            no_scheme=False,
        )
    try:
        target = uuid.UUID(paper_id)
    except ValueError:
        raise _not_found(paper_id) from None
    viewer = parse_user_id(auth.user_id)
    row = teacher_repo.get_visible(target, viewer_id=viewer, viewer_role=role)
    if row is None:
        raise _not_found(paper_id)
    metadata = row.metadata or (row.report.correction.metadata if row.report else None)
    stage = (
        "queued"
        if row.stage == _QUEUED_STAGE
        else row.stage
        if row.stage in _TEACHER_STAGES
        else None
    )
    if row.status is UploadStatus.complete:
        stage = "done"
    return ResolvedPaper(
        paper_id=row.id,
        owner_kind="teacher",
        status=row.status,
        lost=row.stale,
        error=_teacher_error(row.error),
        metadata=metadata,
        storage_path=row.storage_path,
        content_type=row.content_type,
        original_filename=row.original_filename,
        teacher_stage=stage,
        counter=row.progress,
        no_scheme=row.error == NO_SCHEME_MESSAGE,
        link=_batch_link(row, viewer, teacher_repo),
        # A regraded paper that keeps its earlier grade shows the refusal beside it, not instead.
        refused=row.status is not UploadStatus.complete and row.error in PAPER_REFUSAL_MESSAGES,
    )


def _batch_link(
    row: TeacherPaperRow, viewer: uuid.UUID, repo: TeacherPaperRepository
) -> LinkDTO | None:
    """The uploader's view of a batch paper's link. The roster is read only to name a student."""
    if row.batch_id is None or row.uploaded_by != viewer:
        return None
    roster = (
        {s.student_id: s for s in repo.roster_with_classes(viewer)}
        if row.student_id is not None
        else {}
    )
    return effective_link(row, roster)


def _session_offered(choice: PaperChoiceDTO, catalogue: CatalogueService) -> bool:
    """Whether the subject's exam board sits ``choice``'s session.

    The picker hides a session the board never sits, but the API must refuse it too: a stored
    January for a Cambridge paper is a record no screen can label. A subject the catalogue does
    not know gets Cambridge's four, the same answer ``GET /api/reference`` gives.
    """
    board = next((s.board for s in catalogue.subjects() if s.code == choice.subjectCode), None)
    try:
        months = session_month_choices(ExamBoard(board))
    except ValueError:
        months = SESSION_MONTH_CHOICES
    return choice.sessionMonth in {SESSION_MONTH_LABELS[m] for m in months}


def paper_found(metadata: ExamMetadata, catalogue: CatalogueService) -> PaperFoundDTO:
    """The detected exam in display form. Subject name from the catalogue when offered."""
    name = next((s.name for s in catalogue.subjects() if s.code == metadata.subject_code), None)
    return PaperFoundDTO(
        subjectCode=metadata.subject_code,
        subjectName=name,
        paperNumber=metadata.paper_number,
        variant=metadata.paper_variant,
        sessionMonth=metadata.session_month,
        sessionYear=metadata.session_year,
        code=f"{metadata.subject_code}/{metadata.paper_number}{metadata.paper_variant}",
    )


def _window_refusal(
    metadata: ExamMetadata | None, catalogue: CatalogueService, *, own_scheme: bool
) -> str | None:
    """The sentence for a paper outside its subject's window (too old, no public scheme yet).

    Said where the paper is picked, on the paper check, so a student never reaches the "no mark
    scheme" screen for a paper Lemely does not mark, and never starts a run that is refused. A
    student who attached their own scheme is not told a paper is too old (owner decision 147).
    """
    if metadata is None:
        return None
    return catalogue.window_refusal(
        metadata.subject_code,
        metadata.session_month,
        metadata.session_year,
        metadata.paper_number,
        metadata.paper_variant,
        own_scheme=own_scheme,
    )


def _refusal_error(paper: ResolvedPaper, snapshot: ProgressSnapshot | None) -> str | None:
    """The paper's error for a browser; a student's refused run shows its refusal sentence.

    A student's stored failure text is never sent, except the two sentences written for a
    paper Lemely does not mark (a practical test, a retired subject): they say nothing of
    ours, and without one the screen could only say "something went wrong".
    """
    if (
        paper.error is None
        and snapshot is not None
        and snapshot.stage == "refused"
        and snapshot.error in PAPER_REFUSAL_MESSAGES
    ):
        return snapshot.error
    return paper.error


def _load_progress(
    paper_id: str,
    auth: AuthContext,
    upload_repo: StudentUploadRepository,
    teacher_repo: TeacherPaperRepository,
    progress_repo: MarkingProgressRepository,
    catalogue: CatalogueService,
) -> MarkingProgressDTO:
    paper = resolve_paper(paper_id, auth, upload_repo, teacher_repo)
    snapshot = progress_repo.get(paper.paper_id)
    dto = build_progress_dto(
        paper_id=str(paper.paper_id),
        status=paper.status.value,
        lost=paper.lost,
        snapshot=snapshot,
        fallback_stage=paper.teacher_stage,
        counter=paper.counter,
        paper=paper_found(paper.metadata, catalogue) if paper.metadata else None,
        error=_refusal_error(paper, snapshot),
        now=datetime.now(UTC),
    )
    if paper.no_scheme:
        dto = dto.model_copy(update={"stage": "no_scheme"})
    elif paper.refused:
        dto = dto.model_copy(update={"stage": "refused"})
    if paper.link is not None:
        dto = dto.model_copy(update={"link": paper.link})
    if paper.owner_kind == "student" and paper.status is UploadStatus.complete:
        # The screen opens the finished run's result by this id; the upload id is not one.
        attempt_id = upload_repo.get_result_attempt_id(
            user_id=auth.user_id, upload_id=str(paper.paper_id)
        )
        if attempt_id is not None:
            dto = dto.model_copy(update={"attemptId": str(attempt_id)})
    return dto


_ANY_READER = Depends(require_role(Role.student, *STAFF_ROLES))


@router.get("/marking/{paper_id}/progress", response_model=MarkingProgressDTO)
def marking_progress(
    paper_id: str,
    auth: Annotated[AuthContext, _ANY_READER],
    upload_repo: Annotated[StudentUploadRepository, Depends(get_student_upload_repo)],
    teacher_repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
    progress_repo: Annotated[MarkingProgressRepository, Depends(get_marking_progress_repo)],
    catalogue: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> MarkingProgressDTO:
    """Polling fallback: the run's progress right now."""
    return _load_progress(paper_id, auth, upload_repo, teacher_repo, progress_repo, catalogue)


@router.get("/marking/{paper_id}/events")
async def marking_events(
    paper_id: str,
    request: Request,
    auth: Annotated[AuthContext, _ANY_READER],
    upload_repo: Annotated[StudentUploadRepository, Depends(get_student_upload_repo)],
    teacher_repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
    progress_repo: Annotated[MarkingProgressRepository, Depends(get_marking_progress_repo)],
    catalogue: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> StreamingResponse:
    """Live progress over SSE. Authorised before streaming, so a foreign id is a plain 404."""

    def load() -> MarkingProgressDTO:
        return _load_progress(paper_id, auth, upload_repo, teacher_repo, progress_repo, catalogue)

    await anyio.to_thread.run_sync(load)
    return StreamingResponse(
        progress_event_stream(load, is_disconnected=request.is_disconnected),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )


SchemeSource = Literal["own", "official", "none", "unknown"]


def _scheme_source(
    storage_path: str,
    metadata: ExamMetadata | None,
    storage: StorageBackend,
    settings: Settings,
    corpus: SchemeCorpusRepository,
) -> SchemeSource:
    """Where marking will take its scheme from: the student's own, the corpus, or nowhere.

    A storage failure while looking is "unknown" (logged server-side), not an error: the
    own scheme wins over the corpus, so with no answer about it there is no honest one.
    """
    # A scan that sits at the scheme's own key (an upload from before the name was reserved) is
    # not a scheme: reading it as one would mark against the student's own scan.
    if not holds_own_scheme_key(storage_path):
        try:
            storage.download(settings.storage.bucket, sibling_scheme_key(storage_path))
        except StorageObjectNotFoundError:
            pass
        except Exception:
            log.warning("scheme_lookup_failed", exc_info=True)
            return "unknown"
        else:
            return "own"
    if metadata is None:
        return "unknown"
    return "official" if corpus.find_for(metadata) is not None else "none"


#: The one sentence a paper check on an already marked paper shows a browser.
ALREADY_MARKED_MESSAGE = "This paper has already been marked"


def _refuse_while_marking(detail: UploadDetail) -> None:
    """The paper check is for before marking: a run in flight has already read the exam.

    A marked paper is refused too: its result was built on the exam it read, so changing
    the stored exam afterwards would make the result disagree with its own paper.

    "In flight" is ``processing`` and not lost. A run past the stale window is one nothing
    is behind (the same :func:`marking_run_is_lost` the progress routes report), and
    refusing it would leave a paid marking run, perhaps on the wrong paper, as the only exit.
    """
    if detail.status is UploadStatus.complete:
        raise HTTPException(status_code=409, detail=ALREADY_MARKED_MESSAGE)
    if detail.status is UploadStatus.processing and not marking_run_is_lost(
        detail.status, detail.updated_at
    ):
        raise HTTPException(status_code=409, detail=BEING_MARKED_MESSAGE)


def _detect_exam(
    upload_id: uuid.UUID,
    storage_path: str,
    storage: StorageBackend,
    settings: Settings,
    gemini_client: GeminiClient,
) -> ExamMetadata | None:
    """Read the exam off the scan. Never raises: any failure is logged and reads as ``None``.

    Reading the scan back from storage is part of detecting, so a storage error is as
    quiet as a model error. The exception can quote SQL or bucket names: it stays in the log.
    """
    try:
        with tempfile.TemporaryDirectory() as tmp:
            scan_path = Path(tmp) / Path(storage_path).name
            scan_path.write_bytes(storage.download(settings.storage.bucket, storage_path))
            with script_cost_scope(settings, script_key=f"upload:{upload_id}"):
                return ScanMetadataExtractor(gemini_client)(scan_path)
    except Exception:
        log.warning("paper_detect_failed", paper_id=str(upload_id), exc_info=True)
        return None


@router.post("/student/uploads/{paper_id}/detect", response_model=DetectResultDTO)
def detect_paper(
    paper_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    # Detection spends the model: the same soft gate as `/student/correct`, declared after
    # the role guard so a non-student is refused first.
    _verified: Annotated[AuthContext, Depends(require_verified_email)],
    settings: Annotated[Settings, Depends(get_settings)],
    upload_repo: Annotated[StudentUploadRepository, Depends(get_student_upload_repo)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
    corpus: Annotated[SchemeCorpusRepository, Depends(get_scheme_corpus_repo)],
    catalogue: Annotated[CatalogueService, Depends(get_catalogue_service)],
    gemini_client: Annotated[GeminiClient, Depends(get_gemini_client)],
    meter: Annotated[UsageMeter, Depends(get_usage_meter)],
) -> DetectResultDTO:
    """Read which exam this is, once. ``def`` (threadpool): the model call blocks.

    Detection runs under the marking run's cost key (``upload:{id}``) and is stored, so
    ``POST /student/correct`` does not detect again: a paper still costs one detection.
    A failed or unavailable detection (including a scan that cannot be read back) is not
    an error; the screen then asks the student. 409 while the paper is being marked (a
    run past the stale window is lost, not being marked, and is not refused).

    The detected exam is written only while none is set, so a detection that finishes
    after the student chose the paper never overwrites the choice (theirs is returned).

    **Metered as ``mark_paper`` (owner decision 33).** A read that would call the model is
    the ``subject_pending`` pattern of ``POST /student/correct``: before the call the request
    checks every chain the subject could need against the top of the estimate, so a short
    balance is a 402 and no model call. The read runs inside the job, ``bind_subject`` reserves
    on the chain of the subject it found, and the job settles the read's actual cost on exit.
    A block at the bind is a 402 too: nothing is charged or stored. A failure after the
    hold releases it, charged nothing. Marking later finds the stored exam and reads no
    second time, so it costs that much less. A stored exam, a refused paper (404 or 409), or
    detection switched off makes no call and charges nothing.

    Known gaps, recorded for the final review: a failed detection is not remembered, so
    a repeat POST pays again (each at its actual cost); and detection and marking each open
    their own ``script_cost_scope``, so the per-paper cost warning never sees both. The shared
    ``script_key`` on the ``gemini_call`` lines lets logs be summed offline.
    """
    detail = upload_repo.get_detail(user_id=auth.user_id, upload_id=paper_id, log_invalid=True)
    if detail is None:
        raise _not_found(paper_id)
    _refuse_while_marking(detail)
    metadata = detail.metadata
    if metadata is None and llm_key_configured(settings, "scan_metadata"):
        # Raises UsageBlocked (the 402) before any model call: nothing is held yet (the
        # subject is pending), so a refusal leaves nothing to release.
        job = meter.reserve(
            meter.authorize(request_from_auth(auth, MeteredAction.MARK_PAPER, subject_pending=True))
        )
        with job.run():
            detected = _detect_exam(
                detail.id, detail.storage_path, storage, settings, gemini_client
            )
            # Spec §2.2: reserve on the chain for the subject just read (``None`` when the
            # read failed: the student's own balance). Raises UsageBlocked when no payer
            # covers it; ``run`` then releases, and the exam is not stored.
            job.bind_subject(detected.subject_code if detected is not None else None)
            if detected is not None and not upload_repo.set_metadata_if_unset(detail.id, detected):
                # The student chose the paper while the model was reading: that choice stands.
                current = upload_repo.get_detail(user_id=auth.user_id, upload_id=paper_id)
                detected = (current.metadata if current is not None else None) or detected
        metadata = detected
    source = _scheme_source(detail.storage_path, metadata, storage, settings, corpus)
    return DetectResultDTO(
        paper=paper_found(metadata, catalogue) if metadata else None,
        schemeSource=source,
        refusal=_window_refusal(metadata, catalogue, own_scheme=source == "own"),
    )


@router.put("/student/uploads/{paper_id}/paper", response_model=DetectResultDTO)
def choose_paper(
    paper_id: str,
    choice: PaperChoiceDTO,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    # Detection spends the model: the same soft gate as `/student/correct`, declared after
    # the role guard so a non-student is refused first.
    _verified: Annotated[AuthContext, Depends(require_verified_email)],
    settings: Annotated[Settings, Depends(get_settings)],
    upload_repo: Annotated[StudentUploadRepository, Depends(get_student_upload_repo)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
    corpus: Annotated[SchemeCorpusRepository, Depends(get_scheme_corpus_repo)],
    catalogue: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> DetectResultDTO:
    """The student names the paper ("No, change it"); marking uses this, not detection.

    Always written, over a detection or an earlier choice. 409 while the paper is being
    marked, as for detect (a lost run is not refused). 422 when the session is not one the
    subject's exam board sits (January for a Cambridge subject).

    The first check gives the student a fast, specific refusal; the write itself is conditional
    on the same state and serialised with the run claim
    (:meth:`~lemely.db.upload_repo.StudentUploadRepository.set_exam_choice`), so a run that
    claims the paper in between is a 409 and the exam it reads is never one the student was then
    told they had changed.
    """
    if not _session_offered(choice, catalogue):
        raise HTTPException(status_code=422, detail=SESSION_NOT_OFFERED_MESSAGE)
    detail = upload_repo.get_detail(user_id=auth.user_id, upload_id=paper_id, log_invalid=True)
    if detail is None:
        raise _not_found(paper_id)
    _refuse_while_marking(detail)
    metadata = ExamMetadata(
        subject_code=choice.subjectCode,
        paper_number=choice.paperNumber,
        paper_variant=choice.variant,
        session_month=choice.sessionMonth,
        session_year=choice.sessionYear,
    )
    # Read through the module so the one stale window stays the one every reader judges by.
    window = student_routes.MARKING_RUN_STALE_AFTER
    if not upload_repo.set_exam_choice(detail.id, metadata, stale_after=window):
        # A run claimed the paper after the check above, or it was marked or removed meanwhile.
        current = upload_repo.get_detail(user_id=auth.user_id, upload_id=paper_id)
        if current is None:
            raise _not_found(paper_id)
        _refuse_while_marking(current)
        raise HTTPException(status_code=409, detail=BEING_MARKED_MESSAGE)
    source = _scheme_source(detail.storage_path, metadata, storage, settings, corpus)
    return DetectResultDTO(
        paper=paper_found(metadata, catalogue),
        schemeSource=source,
        refusal=_window_refusal(metadata, catalogue, own_scheme=source == "own"),
    )


#: Shown for a paper that is not marked or being marked, yet not the unsent scan this route removes.
NOT_REMOVABLE_MESSAGE = "This paper can't be removed here."


@router.delete("/student/uploads/{paper_id}", status_code=204)
def discard_upload(
    paper_id: str,
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    upload_repo: Annotated[StudentUploadRepository, Depends(get_student_upload_repo)],
) -> Response:
    """Remove a scan the student replaced: sent, never claimed by a marking run.

    The scan flow sends the pages again when pages are added after the first send, and the first
    copy is then left behind. This removes it, and only it: a paper being marked is a 409, a marked
    one is a 409, and the delete itself is conditional on the paper still being unclaimed
    (:meth:`~lemely.db.upload_repo.StudentUploadRepository.delete_unmarked`), so a run that claims
    it between the check and the write is not deleted from under itself. A marked paper is removed
    through ``DELETE /api/student/attempts/{attempt_id}``, which has the integrity hold and the
    review withdrawal. Not yours, malformed, already removed: the same 404 as every route here.
    """
    detail = upload_repo.get_detail(user_id=auth.user_id, upload_id=paper_id)
    if detail is None:
        raise _not_found(paper_id)
    _refuse_while_marking(detail)
    if not upload_repo.delete_unmarked(detail.id):
        # Claimed after the check above, marked or removed meanwhile; or failed, or a lost run.
        current = upload_repo.get_detail(user_id=auth.user_id, upload_id=paper_id)
        if current is None:
            raise _not_found(paper_id)
        _refuse_while_marking(current)
        raise HTTPException(status_code=409, detail=NOT_REMOVABLE_MESSAGE)
    return Response(status_code=204)


@router.put("/student/uploads/{paper_id}/mark-scheme", response_model=DetectResultDTO)
async def attach_mark_scheme(
    paper_id: str,
    mark_scheme: Annotated[UploadFile, File()],
    auth: Annotated[AuthContext, Depends(require_role(Role.student))],
    # Storing a file the next marking run pays to read: the same soft gate as `/student/correct`,
    # declared after the role guard so a non-student is refused first.
    _verified: Annotated[AuthContext, Depends(require_verified_email)],
    settings: Annotated[Settings, Depends(get_settings)],
    upload_repo: Annotated[StudentUploadRepository, Depends(get_student_upload_repo)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
    catalogue: Annotated[CatalogueService, Depends(get_catalogue_service)],
) -> DetectResultDTO:
    """Store the student's own mark scheme beside a scan already uploaded.

    The paper check offers "Upload mark scheme" after the scan is sent. Re-sending the whole
    scan to carry the scheme made a second upload (and a second detection) and dropped a
    paper the student had already changed, so the scheme is attached to the existing upload
    instead. Same refusals as the paper check: 409 while marking and once marked. No model
    call is made here.

    An upload whose scan itself sits at the scheme's key (a scan named ``mark_scheme.pdf``,
    made before that name was reserved) is refused with a 409: storing the scheme would replace
    the scan. Every blocking call (the repository reads and the storage writes) runs off the
    event loop.

    The file is checked before it is kept: the body is read through a bound one byte past
    the cap (413, never buffered whole) and must begin ``%PDF-`` whatever type the client
    declared (415); it is stored as ``application/pdf``, a type the server chose. Storage is
    create-only and the key is fixed, so a second send clears the first before it writes, and a
    send that fails to write puts the first back (:func:`_replace_scheme`).
    The write happens while the upload row is held against a run claiming the paper
    (:meth:`~lemely.db.upload_repo.StudentUploadRepository.run_while_idle`): a run that claims
    it meanwhile waits and then reads the new scheme, and one that claimed it first is a 409
    with nothing written, so the scheme a run reads is never one the student was told was refused.
    """
    detail = await anyio.to_thread.run_sync(
        functools.partial(
            upload_repo.get_detail, user_id=auth.user_id, upload_id=paper_id, log_invalid=True
        )
    )
    if detail is None:
        raise _not_found(paper_id)
    _refuse_while_marking(detail)
    if holds_own_scheme_key(detail.storage_path):
        raise HTTPException(status_code=409, detail=SCHEME_NEEDS_REUPLOAD_MESSAGE)
    data = await mark_scheme.read(MAX_UPLOAD_BYTES + 1)
    check_upload_cap(data, max_bytes=MAX_UPLOAD_BYTES, content_type=mark_scheme.content_type)
    if not looks_like_pdf(data):
        log.warning(
            "upload_refused",
            refusal="scheme_not_pdf",
            byte_size=len(data),
            content_type=mark_scheme.content_type,
        )
        raise HTTPException(status_code=415, detail=SCHEME_NOT_PDF_MESSAGE)
    key = sibling_scheme_key(detail.storage_path)
    stored = await anyio.to_thread.run_sync(
        functools.partial(
            upload_repo.run_while_idle,
            detail.id,
            stale_after=student_routes.MARKING_RUN_STALE_AFTER,
            action=functools.partial(_replace_scheme, storage, settings.storage.bucket, key, data),
        )
    )
    current = await anyio.to_thread.run_sync(
        functools.partial(upload_repo.get_detail, user_id=auth.user_id, upload_id=paper_id)
    )
    if current is None:
        raise _not_found(paper_id)
    if not stored:
        # A run claimed the paper after the first check (or it was marked or removed meanwhile):
        # nothing was written, so the scheme the run reads is the one it would have read anyway.
        _refuse_while_marking(current)
        raise HTTPException(status_code=409, detail=BEING_MARKED_MESSAGE)
    metadata = current.metadata
    paper = await anyio.to_thread.run_sync(paper_found, metadata, catalogue) if metadata else None
    refusal = await anyio.to_thread.run_sync(
        functools.partial(_window_refusal, metadata, catalogue, own_scheme=True)
    )
    # The scheme just stored is the one marking will read ("own" wins over the corpus), so it is
    # reported as it is: reading it back would block on storage to learn what was just written.
    return DetectResultDTO(paper=paper, schemeSource="own", refusal=refusal)


def _replace_scheme(storage: StorageBackend, bucket: str, key: str, data: bytes) -> None:
    """Store ``data`` as the scheme at ``key``; a scheme already there survives a failed write.

    Storage is create-only (no atomic replace), so a replacement is delete then write. The old
    bytes are read first and put back when the write fails, so the student is not left without
    the scheme they had (a correction would then silently use the official one). Only a failure
    of that restore, or a process dying between the delete and the write, loses it.
    """
    try:
        previous: bytes | None = storage.download(bucket, key, max_bytes=MAX_UPLOAD_BYTES)
    except StorageObjectNotFoundError:
        previous = None
    if previous is not None:
        storage.delete(bucket, key)
    try:
        storage.upload(bucket, key, data, "application/pdf")
    except Exception:
        if previous is not None:
            try:
                storage.upload(bucket, key, previous, "application/pdf")
            except Exception:
                log.error("scheme_restore_failed", exc_info=True)
        raise


#: The most bytes the PDF download reads from storage, and the most it sends: the
#: upload cap, so a stored PDF is never refused and a converted image is no larger.
_PDF_MAX_BYTES = MAX_UPLOAD_BYTES


@router.get("/marking/{paper_id}/pdf")
def marking_pdf(
    paper_id: str,
    auth: Annotated[AuthContext, _ANY_READER],
    settings: Annotated[Settings, Depends(get_settings)],
    upload_repo: Annotated[StudentUploadRepository, Depends(get_student_upload_repo)],
    teacher_repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
    storage: Annotated[StorageBackend, Depends(get_storage_backend)],
) -> Response:
    """Download PDF: the scan the server holds, as one PDF, for its owner or visible staff.

    ``def`` (threadpool): the download blocks. Ownership is settled before storage is
    touched. The read stops past :data:`_PDF_MAX_BYTES`; a stored PDF goes back byte for
    byte, and an image is converted in the interactive worker, under the same bound.
    An object gone from storage is the same plain 404 as an unknown paper (the storage
    path stays out of the body). An object over the bound, or a scan the conversion
    refuses (unreadable, a format outside the allowlist, too many frames or pixels, a
    PDF over the bound) is a 415 with one fixed sentence; its reason goes to the log.
    A worker failure is ``sandbox_failure_to_http``'s 503 or 422, as for the preview.
    """
    paper = resolve_paper(paper_id, auth, upload_repo, teacher_repo)
    try:
        data = storage.download(
            settings.storage.bucket, paper.storage_path, max_bytes=_PDF_MAX_BYTES
        )
    except StorageObjectNotFoundError:
        raise _not_found(paper_id) from None
    except StorageObjectTooLargeError:
        log.warning("marking_pdf_refused", paper_id=paper_id, reason="stored_bytes")
        raise HTTPException(status_code=415, detail=SCAN_NOT_CONVERTIBLE_MESSAGE) from None
    try:
        pdf = scan_bytes_as_pdf(data, paper.content_type, _PDF_MAX_BYTES)
    except ScanRejectedError as exc:
        log.warning("marking_pdf_refused", paper_id=paper_id, reason=exc.reason)
        raise HTTPException(status_code=415, detail=SCAN_NOT_CONVERTIBLE_MESSAGE) from exc
    except sandbox.SandboxFailure as exc:
        raise sandbox_failure_to_http(exc, event="marking_pdf_failed", paper_id=paper_id) from exc
    except Exception as exc:
        # The in-process path (sandbox disabled): the converter's own exceptions arrive
        # unchanged. Their text is for the log; the client gets the fixed message.
        log.warning("marking_pdf_failed", paper_id=paper_id, error=str(exc))
        raise HTTPException(status_code=422, detail=SANDBOX_FAILED_DETAIL) from exc
    return Response(
        content=pdf,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{pdf_filename(paper.metadata)}"',
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/teacher/uploads/recent", response_model=RecentUploadsDTO)
def recent_uploads(
    auth: Annotated[AuthContext, Depends(require_role(*STAFF_ROLES))],
    repo: Annotated[TeacherPaperRepository, Depends(get_teacher_paper_repo)],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> RecentUploadsDTO:
    """The teacher's latest uploads, one row per batch (DS11 visibility, newest first)."""
    viewer = parse_user_id(auth.user_id)
    groups = repo.recent_groups(viewer_id=viewer, viewer_role=Role(auth.role), limit=limit)
    rows = [r for g in groups for r in g.papers]
    # Platform admins can see papers but cannot access the review queue.
    open_items = (
        {}
        if Role(auth.role) is Role.platform_admin
        else repo.open_review_counts([r.id for r in rows])
    )
    names = repo.uploader_names({r.uploaded_by for r in rows if r.uploaded_by != viewer})
    taught = repo.classes_taught_by(
        viewer, {r.result_class_id for r in rows if r.result_class_id and r.uploaded_by == viewer}
    )
    own_batches = any(r.uploaded_by == viewer and r.batch_id is not None for r in rows)
    roster = {s.student_id: s for s in repo.roster_with_classes(viewer)} if own_batches else {}
    # One query for every released batch of the viewer's own on the page: the classes each
    # student's copy is filed under. Nobody else's batch gets class results.
    shown = [g for g in groups if g.released and g.papers[0].uploaded_by == viewer]
    classes_of = repo.student_classes_taught_by(
        viewer, {r.student_id for g in shown for r in g.papers if r.student_id is not None}
    )
    return RecentUploadsDTO(
        uploads=[
            recent_group_dto(
                g,
                open_reviews=open_items,
                uploader_name=names.get(g.papers[0].uploaded_by),
                is_uploader=g.papers[0].uploaded_by == viewer,
                roster=roster,
                taught_classes=taught,
                class_results=class_results_of(g.papers, classes_of) if g in shown else [],
            )
            for g in groups
        ]
    )
